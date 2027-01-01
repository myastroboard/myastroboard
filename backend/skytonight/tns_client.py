"""The public list of the Transient Name Server (TNS), the official register of new objects in the sky.

Every supernova, nova or other transient is announced and named there. The TNS publishes its list as
CSV files anybody may download without an account (AstroNote 2026-315): the whole list, written again
after each UT midnight, and what changed during each of the last days. As it recommends, the whole
list is read once, then only the days that are missing.

It asks every program that downloads them to say who is asking, in the ``User-Agent``. This is a name
typed by the administrator (App settings -> Configuration), the only thing sent, and nothing is
downloaded without it. The name of the application is refused: it would make all the instances look
like one person, who would be blocked or contacted in their place.
"""

import csv
import io
import json
import math
import re
import unicodedata
import zipfile
import zlib
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import IO, Any

import requests

from utils import app_settings, outbound, user_identity
from utils.json_values import finite_number
from utils.logging_config import get_logger
from utils.request_activity import yield_to_requests

logger = get_logger(__name__)

_FILES_URL = 'https://www.wis-tns.org/sites/default/files/tns_public_objects/'
OBJECT_PAGE_URL = 'https://www.wis-tns.org/object/'

CONTACT_MIN_LETTERS = 2
CONTACT_MAX_LENGTH = 80

# The whole list is 15 MB (120 MB once unpacked) at the end of 2026, one day about 100 kB
_MAX_BYTES = 60 * 1024 * 1024
_MAX_UNPACKED_BYTES = 600 * 1024 * 1024
_TIMEOUT = (10, 30)
_SECONDS = 240.0

# A file starts with the time it covers, then the names of the columns
_LINES_BEFORE_HEADER = 5
_ROWS_BETWEEN_PAUSES = 500
# What the TNS answers for a day it has not published yet, or not anymore
_NOT_THERE = frozenset({401, 404, 410})

_NEEDED_COLUMNS = (
    'name_prefix',
    'name',
    'ra',
    'declination',
    'redshift',
    'type',
    'discoverydate',
    'discoverymag',
    'filter',
    'internal_names',
    'creationdate',
    'lastmodified',
)

# 2024D, 2026ahvu. Everything else read from the file is either a number, a date or cut to these characters
_NAME = re.compile(r'[12][0-9]{3}(?:[A-Z]|[a-z]{2,7})')
_PREFIX = re.compile(r'[A-Z]{2,4}')
_UNUSUAL = re.compile(r'[^A-Za-z0-9 .,:+*/()\[\]_-]')
_TEXT_MAX_LENGTH = 60

# A word beginning with "myastro", or "myastroboard" anywhere, however they are spaced. "Tommy Astrolabe"
# is somebody's name.
_BETWEEN_LETTERS = r'[\W_]*'
_APPLICATION_NAME = re.compile(
    rf"(?<![^\W_]){_BETWEEN_LETTERS.join('myastro')}|{_BETWEEN_LETTERS.join('myastroboard')}"
)
# How a file may be packed: the two ways every ZIP reader knows
_COMPRESSIONS = frozenset({zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED})
_UNREADABLE = (csv.Error, zipfile.BadZipFile, zlib.error, OSError)


class ContactNameError(ValueError):
    """A name that cannot be sent to the TNS. ``key`` is the i18n key of the reason."""

    def __init__(self, message: str, key: str):
        super().__init__(message)
        self.key = key


class TnsRefused(requests.RequestException):
    """The TNS does not accept the request: the name it was given, or this server."""


@dataclass(frozen=True)
class TnsRow:
    """One object of the list. Times are UTC; ``type`` is empty until a spectrum says what it is."""

    prefix: str
    name: str
    type: str
    ra_deg: float
    dec_deg: float
    redshift: float | None
    discovered: datetime
    magnitude: float | None
    filter: str
    other_names: str
    reported: datetime
    modified: datetime


# --- Who is asking -------------------------------------------------------------------------


def normalize_contact_name(value: Any) -> str:
    """The name to give to the TNS as it is stored, '' for none. Raises ``ContactNameError``."""
    try:
        name = user_identity.normalize_display_name(value, CONTACT_MAX_LENGTH)
    except user_identity.ProfileError as error:
        if error.key.endswith('_length'):
            raise ContactNameError('The name is too long', 'settings.tns_name_too_long') from error
        raise ContactNameError('The name contains invalid characters', 'settings.tns_name_invalid') from error
    if not name:
        return ''
    if sum(char.isalpha() for char in name) < CONTACT_MIN_LETTERS:
        raise ContactNameError('The name is not one', 'settings.tns_name_invalid')
    letters = unicodedata.normalize('NFKD', user_identity.name_key(name))
    if _APPLICATION_NAME.search(''.join(char for char in letters if not unicodedata.combining(char))):
        raise ContactNameError('The name of the application is not accepted', 'settings.tns_name_application')
    return name


def contact_name() -> str:
    """The name the administrator gave, '' when there is none: nothing is downloaded, and nothing is shown."""
    try:
        return normalize_contact_name(app_settings.get_tns_contact_name())
    except ContactNameError:
        # A restored backup is written as it is
        return ''


def user_agent(contact_name: str) -> str:
    """The marker of a visitor without an account. JSON in ASCII: no name can add anything to the header."""
    marker = {'tns_id': 0, 'type': 'guest', 'name': contact_name}
    return 'tns_marker' + json.dumps(marker, ensure_ascii=True, separators=(',', ':'))


# --- Files ---------------------------------------------------------------------------------


def _download(file_name: str, contact_name: str) -> bytes | None:
    """The content of one file, None when the TNS does not have it. Raises ``requests.RequestException``."""
    response = outbound.get(
        _FILES_URL + file_name,
        timeout=_TIMEOUT,
        seconds=_SECONDS,
        max_bytes=_MAX_BYTES,
        headers={'User-Agent': user_agent(contact_name)},
    )
    if response.status_code == requests.codes.forbidden:
        raise TnsRefused('The TNS refused the request')
    if response.status_code in _NOT_THERE:
        return None
    response.raise_for_status()
    return response.content


def download_list(contact_name: str) -> bytes:
    """The whole list (ZIP). Raises ``requests.RequestException``."""
    content = _download('tns_public_objects.csv.zip', contact_name)
    if content is None:
        raise requests.RequestException('The list of the TNS is not where it was')
    return content


def download_day(day: date, contact_name: str) -> bytes | None:
    """What changed on one UT day (ZIP), None when that day is not available."""
    return _download(f'tns_public_objects_{day:%Y%m%d}.csv.zip', contact_name)


# --- Reading -------------------------------------------------------------------------------


class _Limited(io.RawIOBase):
    """A file that fails once more than expected has been unpacked from it."""

    def __init__(self, source: IO[bytes], limit: int):
        self._source = source
        self._left = limit

    def readable(self) -> bool:
        return True

    def readinto(self, buffer: Any) -> int:
        data = self._source.read(len(buffer))
        self._left -= len(data)
        if self._left < 0:
            raise ValueError('The list is larger than expected')
        buffer[: len(data)] = data
        return len(data)


def _utc(text: str) -> datetime | None:
    try:
        moment = datetime.fromisoformat(text.strip())
    except ValueError:
        return None
    return moment.replace(tzinfo=UTC) if moment.tzinfo is None else moment.astimezone(UTC)


def _text(value: str) -> str:
    return ' '.join(_UNUSUAL.sub(' ', value[:400]).split())[:_TEXT_MAX_LENGTH].strip(' ,')


def _row(cells: dict[str, str]) -> TnsRow | None:
    """The object of one line, None when it has no usable name, position or date."""
    name, prefix = cells['name'].strip(), cells['name_prefix'].strip()
    ra, dec = finite_number(cells['ra']), finite_number(cells['declination'])
    discovered = _utc(cells['discoverydate'])
    if not _NAME.fullmatch(name) or not _PREFIX.fullmatch(prefix) or discovered is None:
        return None
    if ra is None or dec is None or not 0.0 <= ra <= 360.0 or not -90.0 <= dec <= 90.0:
        return None
    reported = _utc(cells['creationdate']) or discovered
    return TnsRow(
        prefix=prefix,
        name=name,
        type=_text(cells['type']),
        ra_deg=math.fmod(ra, 360.0),
        dec_deg=dec,
        redshift=finite_number(cells['redshift'], minimum=-0.1, maximum=20.0),
        discovered=discovered,
        # 0 stands for "not measured"
        magnitude=finite_number(cells['discoverymag'], maximum=40.0) or None,
        filter=_text(cells['filter']),
        other_names=_text(cells['internal_names']),
        reported=reported,
        modified=_utc(cells['lastmodified']) or reported,
    )


def read_rows(content: bytes, since: date) -> tuple[date | None, Iterator[TnsRow]]:
    """``(day the file was written for, its objects discovered since that date)``.

    Raises ``ValueError`` when the content is not such a list. The objects are read as they are asked
    for, without ever holding the file unpacked in memory, and can raise it too.
    """
    try:
        archive = zipfile.ZipFile(io.BytesIO(content))
        members = [info for info in archive.infolist() if info.filename.endswith('.csv')]
        if len(members) != 1 or members[0].compress_type not in _COMPRESSIONS:
            raise ValueError('The archive of the TNS does not hold one list')
        source = io.BufferedReader(_Limited(archive.open(members[0]), _MAX_UNPACKED_BYTES))
    except (zipfile.BadZipFile, NotImplementedError, RuntimeError, OSError) as error:
        raise ValueError('The TNS did not send a readable archive') from error

    lines = csv.reader(io.TextIOWrapper(source, encoding='utf-8', errors='replace', newline=''))
    written_for: date | None = None
    positions: dict[str, int] = {}
    try:
        for _ in range(_LINES_BEFORE_HEADER):
            cells = next(lines, [])
            if 'name_prefix' in cells:
                positions = {column: cells.index(column) for column in _NEEDED_COLUMNS if column in cells}
                break
            stamp = _utc(cells[0][:10]) if cells else None
            written_for = stamp.date() if stamp else written_for
    except _UNREADABLE as error:
        raise ValueError('The list of the TNS cannot be read') from error
    if len(positions) != len(_NEEDED_COLUMNS):
        raise ValueError('The list of the TNS does not have the expected columns')
    return written_for, _rows(lines, positions, since.isoformat())


def _rows(lines: Iterator[list[str]], positions: dict[str, int], since: str) -> Iterator[TnsRow]:
    discovered, last = positions['discoverydate'], max(positions.values())
    try:
        for number, cells in enumerate(lines):
            if number % _ROWS_BETWEEN_PAUSES == 0:
                yield_to_requests()
            # Most of the list is years old: the date is compared as text before anything is converted
            if len(cells) <= last or cells[discovered] < since:
                continue
            row = _row({column: cells[position] for column, position in positions.items()})
            if row is not None:
                yield row
    except _UNREADABLE as error:
        raise ValueError('The list of the TNS cannot be read to its end') from error


def days_between(first: date, last: date) -> list[date]:
    """The days from ``first`` to ``last``, both included."""
    return [first + timedelta(days=number) for number in range((last - first).days + 1)]
