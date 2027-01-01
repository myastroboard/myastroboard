"""Order names the way a person reads them: "M 2" before "M 10"."""

import re
from typing import Any

_PARTS = re.compile(r'[0-9]+|[^0-9]+')


def natural_key(text: str) -> tuple[Any, ...]:
    """Sort key of a name.

    A number is compared by its length then its digits, never converted: a name is free text,
    and not every digit character or digit run converts to a number.
    """
    parts: list[Any] = []
    for part in _PARTS.findall(text):
        if part[0] in '0123456789':
            digits = part.lstrip('0')
            parts.append((0, len(digits), digits))
        else:
            parts.append((1, 0, part.casefold()))
    return tuple(parts)
