"""What a value read from JSON may be, so that one odd value never breaks a page others open.

Python's ``json`` accepts more than JSON has: ``NaN``, ``Infinity``, ``1e999`` and lists nested
thousands of levels deep. A browser refuses the first ones, and copying or walking the last ones
fails. Records of one member are shown to the others (shared Astrodex, shared equipment, the
Community), so such a value is stopped at each border:

- a request body is refused (:func:`loads_strict`, used by ``utils.json_provider``);
- the database never stores one (:func:`dumps_finite`), and a value stored earlier is read as
  "no value" (:func:`loads_tolerant`): the rest of the record stays usable.

:func:`text_or_empty` and :func:`finite_number` do the same for one field: the feature modules use
them on the fields they compare, sort or add up.
"""

import json
import math
from collections.abc import Callable
from typing import Any

from utils import _sanitize_for_json

# Far beyond what any page of the application sends or stores (less than 10 levels).
MAX_DEPTH = 32
# The largest whole number SQLite and most JSON readers hold.
_MAX_INTEGER = 2**63 - 1


def _containers(values: list[Any]) -> list[Any]:
    """The lists and objects directly inside the given lists and objects."""
    found: list[Any] = []
    for value in values:
        found.extend(child for child in (value.values() if isinstance(value, dict) else value) if _is_container(child))
    return found


def _is_container(value: Any) -> bool:
    return isinstance(value, (dict, list))


def _deepest_allowed(value: Any, text: str) -> list[Any]:
    """The lists and objects of the last allowed level (empty for nearly every value)."""
    # A text with this few brackets cannot be nested deeper: most values stop here.
    if text.count('[') + text.count('{') <= MAX_DEPTH or not _is_container(value):
        return []
    level = [value]
    for _ in range(MAX_DEPTH - 1):
        level = _containers(level)
        if not level:
            return []
    return level


def _refuse_constant(name: str) -> None:
    raise ValueError(f'{name} is not a JSON number')


def _strict_float(text: str) -> float:
    value = float(text)
    if not math.isfinite(value):
        raise ValueError('number out of range')
    return value


def _float_or_none(text: str) -> float | None:
    value = float(text)
    return value if math.isfinite(value) else None


def _strict_int(text: str) -> int:
    value = int(text)
    if abs(value) > _MAX_INTEGER:
        raise ValueError('number out of range')
    return value


_STRICT_DECODER = json.JSONDecoder(parse_constant=_refuse_constant, parse_float=_strict_float, parse_int=_strict_int)
_TOLERANT_DECODER = json.JSONDecoder(parse_constant=lambda _name: None, parse_float=_float_or_none)


def loads_strict(data: str | bytes) -> Any:
    """Parse JSON received from a client; ``ValueError`` for anything that is not plain JSON.

    Refuses ``NaN``, ``Infinity``, numbers out of range and values nested deeper than
    :data:`MAX_DEPTH`.
    """
    text = data if isinstance(data, str) else data.decode(json.detect_encoding(data), 'surrogatepass')
    try:
        value = _STRICT_DECODER.decode(text)
    except RecursionError:
        raise ValueError('nested too deeply') from None
    if _containers(_deepest_allowed(value, text)):
        raise ValueError('nested too deeply')
    return value


def loads_tolerant(text: str) -> Any:
    """Parse JSON of our own (database, archive): an odd value becomes None, the rest is kept."""
    value = _TOLERANT_DECODER.decode(text)
    for container in _deepest_allowed(value, text):
        for key, child in list(container.items() if isinstance(container, dict) else enumerate(container)):
            if _is_container(child):
                container[key] = None
    return value


def dumps_finite(value: Any, *, default: Callable[[Any], Any] | None = None, **options: Any) -> str:
    """``json.dumps`` whose output is always valid JSON: NaN and infinite numbers become ``null``."""
    try:
        return json.dumps(value, default=default, allow_nan=False, **options)
    except ValueError:
        # Rare, so the copy without them is made only now.
        clean_default = (lambda item: _sanitize_for_json(default(item))) if default else None
        return json.dumps(_sanitize_for_json(value), default=clean_default, allow_nan=False, **options)


def text_or_empty(value: Any, max_length: int | None = None) -> str:
    """A text field as a string: a number becomes its digits, a list or an object is no text."""
    if isinstance(value, str):
        text = value
    elif isinstance(value, (int, float)) and not isinstance(value, bool):
        text = str(value)
    else:
        return ''
    return text if max_length is None else text[:max_length]


def finite_number(value: Any, minimum: float | None = None, maximum: float | None = None) -> float | None:
    """A numeric field as a finite float within the bounds, or None."""
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        return None
    try:
        number = float(value)
    except ValueError, OverflowError:
        return None
    if not math.isfinite(number):
        return None
    if (minimum is not None and number < minimum) or (maximum is not None and number > maximum):
        return None
    return number


def text_error(data: dict[str, Any], limits: dict[str, int]) -> str | None:
    """Why a client's text fields cannot be stored, or None: each one is absent, null or a short text."""
    for field, max_length in limits.items():
        value = data.get(field)
        if value is None:
            continue
        if not isinstance(value, str):
            return f'{field} must be a text'
        if len(value) > max_length:
            return f'{field} is too long ({max_length} characters at most)'
    return None
