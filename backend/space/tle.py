"""The orbital elements (TLE) of a crewed station, read from the answer of a satellite service.

Two lines of 69 characters, each ended by a checksum. The search for passes follows the station from
these numbers, so its cost and its result depend on them: elements that are damaged, that belong to
another satellite, or that no crewed station can have are refused before they are used or stored.
"""

import json
import re

# An answer holds a few lines
TLE_MAX_BYTES = 64 * 1024

# A crewed station makes 15 to 16 revolutions a day on a nearly circular orbit
_REVOLUTIONS_PER_DAY = (14.0, 17.0)
_MAX_ECCENTRICITY = 0.05

_LINE_LENGTH = 69
_DAY_OF_YEAR = r'(?:  [0-9]| [0-9]{2}|[0-9]{3})\.[0-9]{8}'
_ANGLE = r'(?:  [0-9]| [0-9]{2}|[0-9]{3})\.[0-9]{4}'
_LINE_1 = re.compile(rf'1 (?P<number>[ 0-9]{{5}})[A-Z ] [ 0-9A-Z]{{8}} [0-9]{{2}}{_DAY_OF_YEAR} [ -~]+')
_LINE_2 = re.compile(
    rf'2 (?P<number>[ 0-9]{{5}}) {_ANGLE} {_ANGLE} (?P<eccentricity>[0-9]{{7}}) {_ANGLE} {_ANGLE} '
    r'(?P<revolutions>[ 0-9][0-9]\.[0-9]{8})[ 0-9]{6}'
)


def _has_valid_checksum(line: str) -> bool:
    """The last digit is the sum of the others, where a minus sign counts for one."""
    total = sum(1 if char == '-' else int(char) for char in line[:-1] if char == '-' or char.isdigit())
    return line[-1:] == str(total % 10)


def is_station_tle(line1: str, line2: str, catalogue_number: int) -> bool:
    """True when both lines are intact and are plausible elements of that station."""
    first, second = _LINE_1.fullmatch(line1), _LINE_2.fullmatch(line2)
    if first is None or second is None:
        return False
    if not all(len(line) == _LINE_LENGTH and _has_valid_checksum(line) for line in (line1, line2)):
        return False
    if {first['number'].strip(), second['number'].strip()} != {str(catalogue_number)}:
        return False
    slowest, fastest = _REVOLUTIONS_PER_DAY
    return (
        slowest <= float(second['revolutions']) <= fastest and float(f"0.{second['eccentricity']}") <= _MAX_ECCENTRICITY
    )


def find_station_tle(answer: str, catalogue_number: int) -> tuple[str, str] | None:
    """The two lines of that station in the answer of a service (JSON or plain text), if they are there."""
    try:
        data = json.loads(answer)
    except ValueError:
        data = None  # plain text, as Celestrak sends it
    if isinstance(data, dict):
        lines = [str(data.get('line1') or ''), str(data.get('line2') or '')]
    else:
        lines = answer.splitlines()
    lines = [line.strip() for line in lines if line.strip()]
    for line1, line2 in zip(lines, lines[1:], strict=False):
        if is_station_tle(line1, line2, catalogue_number):
            return line1, line2
    return None
