"""Observation Log import from FITS headers (v1.10).

The browser reads the header of each file and sends a short record per file; the
pictures never leave the user's machine. This module turns those records into a
reviewable import (nights, targets, filters, equipment, merge with nights already
logged), then applies the reviewed import to the Observation Log.

What the browser sends per file (everything else in the header stays on the machine,
the observing site above all):

    object, date_obs (UTC), date_loc (site local time, when the software writes it),
    exposure (s), filter, imagetyp, telescop, instrume, eqmode, stack_count,
    total_exposure (s)

DATE-LOC against DATE-OBS gives the site's UTC offset without its position: nights and
times are then read at the site, which matters for a remote telescope seen from home.

Rules decided with the maintainer (feature-fits-import.md):

- a night already logged at the same date and place is completed, never duplicated:
  per filter the larger frame count wins, so importing the same folder twice changes
  nothing;
- the panels of a mosaic ("M31 panel 2", "mosaic_M 31") make one entry for the target;
- unit frames are counted; a stacked file (Seestar, Dwarf) is used only when its group
  has no unit frame, and then the largest stack (stacked files are cumulative);
- calibration frames (dark, flat, bias) are left out.

The equipment a camera maps to is remembered per user, keyed on (TELESCOP, EQMODE):
the same Seestar sits in an alt-az and an equatorial bundle, so the device alone does
not name one combination. A free-text OBJECT the user associated by hand is
remembered the same way, and so is the equipment filter a FILTER value is linked to.
All live in the ``fits_mappings`` document; the equipment and filter links show as a
FITS badge on their Equipment cards, where they can be forgotten.
"""

import re
import string
import uuid
from collections.abc import Callable, Sequence
from datetime import UTC, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from db import documents
from observation import observation_sessions, target_coordinates, wishlist
from utils.constants import SKYTONIGHT_PREFERRED_NAME_ORDER
from utils.constellation_names import full_constellation_name
from utils.logging_config import get_logger

logger = get_logger(__name__)

MAPPINGS_KIND = 'fits_mappings'

# A night of 2,000 unit frames is a long one; 20,000 records cover a large folder of
# several nights while keeping one request bounded.
MAX_FRAMES = 20_000
# Several years of nights fit in one import; more than that is not a folder of pictures
MAX_NIGHTS = 400
MAX_GROUPS = 3000
MAX_FILTER_ROWS = 10_000
MAX_MAPPINGS = 200
TEXT_MAX = 120
EXPOSURE_MAX_SECONDS = 86_400
STACK_MAX = 1_000_000

# A night runs from local noon to the next local noon: a frame taken at 02:00 belongs
# to the evening before, as an observer reads it.
NIGHT_PIVOT_HOURS = 12
# Widest UTC offset in use (Line Islands, UTC+14); the site offset is rounded to it
MAX_UTC_OFFSET_MINUTES = 14 * 60
UTC_OFFSET_STEP_MINUTES = 15

# Breakdown label of frames without a FILTER header, next to named filters (a row
# needs a name; a group with no named filter at all keeps plain totals instead)
NO_FILTER_LABEL = 'No filter'

_CALIBRATION_WORDS = ('dark', 'flat', 'bias', 'offset', 'calib')

# "M31 panel 2", "M 31 - Panneau 3", "NGC 7000 tile 1", "M31_P2", "M31 Mosaic 2"
_PANEL_SUFFIX = re.compile(
    # Starts at the keyword, not at the separators before it: a leading [\s_-]* makes search()
    # rescan a long run of separators from every position in it (quadratic, CodeQL py/polynomial-redos)
    r'(?:panel|panneau|pannello|tile|pane|mosaic|mosaique|p)[\s_-]*(\d{1,3})\s*$',
    re.IGNORECASE,
)
_SEPARATORS = string.whitespace + '_-'
_MOSAIC_PREFIX = re.compile(r'^\s*mosaic[\s_-]+', re.IGNORECASE)


class ImportError_(Exception):
    """An import request that cannot be applied; ``code`` is the API error key."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def check_size(nights: Sequence[Any]) -> None:
    """Refuse an import with more nights, targets or filter rows than any real one, before working on it."""
    groups = [
        group
        for night in nights
        if isinstance(night, dict) and isinstance(night.get('groups'), list)
        for group in night['groups']
        if isinstance(group, dict)
    ]
    rows = sum(len(group['filters']) for group in groups if isinstance(group.get('filters'), list))
    if len(nights) > MAX_NIGHTS or len(groups) > MAX_GROUPS or rows > MAX_FILTER_ROWS:
        raise ImportError_('import_too_large')


# --- Cleaning ---------------------------------------------------------------------------


def _text(value: Any, max_length: int = TEXT_MAX) -> str:
    if value is None:
        return ''
    text = str(value).replace('\x00', '').strip()
    return text[:max_length]


def _number(value: Any, maximum: float) -> float | None:
    if isinstance(value, bool) or value is None or value == '':
        return None
    try:
        number = float(value)
    except TypeError, ValueError, OverflowError:
        return None
    if number != number or number < 0 or number > maximum:  # NaN or out of range
        return None
    return number


def _parse_utc(value: Any) -> datetime | None:
    """Parse a FITS DATE-OBS (ISO 8601, UTC unless it says otherwise)."""
    text = _text(value, 40)
    if not text:
        return None
    if text.endswith('Z'):
        text = text[:-1]
    try:
        moment = datetime.fromisoformat(text)
    except ValueError:
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    return moment.astimezone(UTC)


def site_offset(date_loc: Any, date_obs: datetime | None) -> timedelta | None:
    """The site's UTC offset from DATE-LOC and DATE-OBS, to the quarter hour; None when unknown."""
    text = _text(date_loc, 40)
    if not text or date_obs is None:
        return None
    try:
        local = datetime.fromisoformat(text.removesuffix('Z'))
    except ValueError:
        return None
    seconds = (local.replace(tzinfo=None) - date_obs.astimezone(UTC).replace(tzinfo=None)).total_seconds()
    minutes = round(seconds / 60 / UTC_OFFSET_STEP_MINUTES) * UTC_OFFSET_STEP_MINUTES
    if abs(minutes) > MAX_UTC_OFFSET_MINUTES:
        return None
    return timedelta(minutes=minutes)


def is_calibration(imagetyp: Any) -> bool:
    """True for a dark, flat, bias or offset frame (IMAGETYP / FRAME header)."""
    text = _text(imagetyp).lower()
    return any(word in text for word in _CALIBRATION_WORDS)


def coerce_frame(raw: Any) -> dict[str, Any] | None:
    """One file record from the browser, cleaned; None when it is not a dict."""
    if not isinstance(raw, dict):
        return None
    eqmode = raw.get('eqmode')
    eq_text = _text(eqmode, 8)
    date_obs = _parse_utc(raw.get('date_obs'))
    stack_count = _number(raw.get('stack_count'), STACK_MAX)
    if stack_count is not None and stack_count <= 1:
        # NCOMBINE = 1 / STACKCNT = 1: a single sub, not a stack
        stack_count = None
    return {
        'object': _text(raw.get('object')),
        'date_obs': date_obs,
        'utc_offset': site_offset(raw.get('date_loc'), date_obs),
        'exposure': _number(raw.get('exposure'), EXPOSURE_MAX_SECONDS),
        'filter': _text(raw.get('filter'), 64),
        'imagetyp': _text(raw.get('imagetyp'), 40),
        'telescop': _text(raw.get('telescop')),
        'instrume': _text(raw.get('instrume')),
        'eqmode': eq_text,
        'stack_count': stack_count,
        'total_exposure': _number(raw.get('total_exposure'), EXPOSURE_MAX_SECONDS * 30),
    }


def split_panel(object_text: str) -> tuple[str, str | None]:
    """``("M31 panel 2")`` -> ``("M31", "2")``; a name without a panel keeps None."""
    text = _MOSAIC_PREFIX.sub('', object_text).strip()
    match = _PANEL_SUFFIX.search(text)
    if match:
        prefix = text[: match.start()].strip(_SEPARATORS)
        # A prefix made only of separators leaves no object name to keep
        if prefix:
            return prefix, match.group(1)
    return text, None


def normalize_object(object_text: str) -> str:
    """The key a free-text OBJECT is grouped and remembered by."""
    return re.sub(r'[\s_-]+', '', object_text).lower()


def timezone_for(name: Any) -> ZoneInfo:
    """A ZoneInfo for *name*, UTC when it is unknown."""
    try:
        return ZoneInfo(_text(name, 64) or 'UTC')
    except ZoneInfoNotFoundError, ValueError:
        return ZoneInfo('UTC')


def night_of(local: datetime) -> str:
    """The observing night (local noon to noon) a local time belongs to."""
    return (local - timedelta(hours=NIGHT_PIVOT_HOURS)).date().isoformat()


def night_date(moment: datetime, tz: ZoneInfo) -> str:
    """The observing night a UTC moment belongs to, read in *tz*."""
    return night_of(moment.astimezone(tz).replace(tzinfo=None))


def local_moment(frame: dict[str, Any], tz: ZoneInfo) -> datetime:
    """A frame's time at the site (its own UTC offset when known), else in *tz*."""
    if frame['utc_offset'] is not None:
        return (frame['date_obs'] + frame['utc_offset']).replace(tzinfo=None)
    return frame['date_obs'].astimezone(tz).replace(tzinfo=None)


# --- Remembered mappings ----------------------------------------------------------------


MAPPING_KINDS = ('equipment', 'objects', 'filters')


def _empty_mappings() -> dict[str, Any]:
    return {kind: [] for kind in MAPPING_KINDS}


def load_mappings(user_id: str) -> dict[str, Any]:
    """The user's remembered camera -> combination and OBJECT -> target mappings."""
    stored = documents.get_document(user_id, MAPPINGS_KIND)
    data = _empty_mappings()
    if isinstance(stored, dict):
        for key in MAPPING_KINDS:
            rows = stored.get(key)
            if isinstance(rows, list):
                data[key] = [row for row in rows if isinstance(row, dict)]
    return data


def save_mappings(user_id: str, data: dict[str, Any]) -> bool:
    try:
        documents.put_document(user_id, MAPPINGS_KIND, data)
        return True
    except Exception as error:  # noqa: BLE001 - reported to the caller as a failed save
        logger.error(f'Could not save FITS mappings for user {user_id}: {error}')
        return False


def equipment_key(telescop: str, eqmode: str) -> tuple[str, str]:
    return telescop.strip().lower(), eqmode.strip()


def find_equipment_mapping(mappings: dict[str, Any], telescop: str, eqmode: str) -> dict[str, Any] | None:
    key = equipment_key(telescop, eqmode)
    for row in mappings.get('equipment', []):
        if equipment_key(_text(row.get('telescop')), _text(row.get('eqmode'), 8)) == key:
            return row
    return None


def find_object_mapping(mappings: dict[str, Any], object_text: str) -> dict[str, Any] | None:
    key = normalize_object(object_text)
    for row in mappings.get('objects', []):
        if row.get('key') == key:
            return row
    return None


def remember_equipment(
    mappings: dict[str, Any], telescop: str, eqmode: str, instrume: str, combination_id: str
) -> None:
    now = datetime.now(UTC).isoformat()
    row = find_equipment_mapping(mappings, telescop, eqmode)
    if row is None:
        rows = mappings.setdefault('equipment', [])
        if len(rows) >= MAX_MAPPINGS:
            rows.sort(key=lambda item: str(item.get('updated_at') or ''))
            del rows[0]
        rows.append(
            {
                'id': str(uuid.uuid4()),
                'telescop': telescop,
                'eqmode': eqmode,
                'instrume': instrume,
                'combination_id': combination_id,
                'created_at': now,
                'updated_at': now,
            }
        )
        return
    row['combination_id'] = combination_id
    row['instrume'] = instrume or row.get('instrume') or ''
    row['updated_at'] = now


def find_filter_mapping(mappings: dict[str, Any], telescop: str, filter_value: str) -> dict[str, Any] | None:
    """The equipment filter a camera's FILTER value was linked to.

    Keyed on the camera too: the "LP" of a Seestar is its built-in filter, not the LP
    filter of another setup.
    """
    key = (telescop.strip().lower(), normalize_object(filter_value))
    for row in mappings.get('filters', []):
        if (_text(row.get('telescop')).lower(), normalize_object(_text(row.get('filter'), 64))) == key:
            return row
    return None


def remember_filter(mappings: dict[str, Any], telescop: str, filter_value: str, filter_id: str) -> None:
    now = datetime.now(UTC).isoformat()
    if not filter_value or not filter_id:
        return
    row = find_filter_mapping(mappings, telescop, filter_value)
    if row is None:
        rows = mappings.setdefault('filters', [])
        if len(rows) >= MAX_MAPPINGS:
            rows.sort(key=lambda item: str(item.get('updated_at') or ''))
            del rows[0]
        rows.append(
            {
                'id': str(uuid.uuid4()),
                'telescop': telescop,
                'filter': filter_value,
                'filter_id': filter_id,
                'created_at': now,
                'updated_at': now,
            }
        )
        return
    row['filter_id'] = filter_id
    row['updated_at'] = now


# The filter family a FILTER header value names, and how an equipment filter of that family
# is recognised: by its type, or by a word of its name ("Baader H-Alpha 7nm") when its type
# fits the family (an "L-eXtreme" dual-band filter is not a luminance filter).
_NARROWBAND_TYPES = frozenset({'Narrowband', 'Other', ''})
_COLOUR_TYPES = frozenset({'LRGB', 'RGB', 'Luminance', 'Other', ''})
_FILTER_FAMILIES: dict[str, tuple[frozenset[str], frozenset[str], frozenset[str], tuple[str, ...]]] = {
    # family: (header values, its own types, types a name word may come with, name words)
    'ha': (
        frozenset({'ha', 'h', 'halpha', 'hydrogenalpha'}),
        frozenset({'H-Alpha'}),
        _NARROWBAND_TYPES,
        ('halpha', 'ha'),
    ),
    'oiii': (frozenset({'oiii', 'o3'}), frozenset({'OIII'}), _NARROWBAND_TYPES, ('oiii', 'o3')),
    'sii': (frozenset({'sii', 's2'}), frozenset({'SII'}), _NARROWBAND_TYPES, ('sii', 's2')),
    'l': (frozenset({'l', 'lum', 'luminance'}), frozenset({'Luminance'}), _COLOUR_TYPES, ('luminance', 'lum', 'l')),
    'r': (frozenset({'r', 'red'}), frozenset(), _COLOUR_TYPES, ('red', 'r')),
    'g': (frozenset({'g', 'green'}), frozenset(), _COLOUR_TYPES, ('green', 'g')),
    'b': (frozenset({'b', 'blue'}), frozenset(), _COLOUR_TYPES, ('blue', 'b')),
}


def _name_words(name: str) -> set[str]:
    """Words of a filter name, plus each pair joined ("H-Alpha" gives "h", "alpha", "halpha")."""
    words = [word for word in re.split(r'[^a-z0-9]+', name.lower()) if word]
    return {*words, *(first + second for first, second in zip(words, words[1:], strict=False))}


def _family_matches(filter_value: str, usable: dict[str, dict[str, Any]]) -> list[str]:
    """Ids of the usable filters of the family *filter_value* names (none for an unknown value)."""
    wanted = normalize_object(filter_value)
    for values, types, name_types, words in _FILTER_FAMILIES.values():
        if wanted not in values:
            continue
        matches = []
        for filter_id, item in usable.items():
            filter_type = _text(item.get('filter_type'), 64)
            named = filter_type in name_types and _name_words(_text(item.get('name'), 120)) & set(words)
            if filter_type in types or named:
                matches.append(filter_id)
        return matches
    return []


def suggest_filter(
    mappings: dict[str, Any], telescop: str, filter_value: str, equipment_filters: Sequence[dict[str, Any]]
) -> tuple[str | None, bool]:
    """(equipment filter id, came from a remembered mapping) for one FILTER value.

    A remembered link wins when its filter is still usable; else a filter whose name
    matches the header value (case, spaces and dashes ignored); else the only filter of
    the family the value names ("Ha" -> the one H-Alpha filter). Two candidates of the
    family suggest nothing: the user picks, and the choice is remembered.
    """
    if not filter_value:
        return None, False
    usable = {str(item.get('id')): item for item in equipment_filters if isinstance(item, dict) and item.get('id')}
    remembered = find_filter_mapping(mappings, telescop, filter_value)
    if remembered and str(remembered.get('filter_id')) in usable:
        return str(remembered['filter_id']), True
    wanted = normalize_object(filter_value)
    for filter_id, item in usable.items():
        if normalize_object(_text(item.get('name'), 120)) == wanted:
            return filter_id, False
    family = _family_matches(filter_value, usable)
    if len(family) == 1:
        return family[0], False
    return None, False


def remember_object(mappings: dict[str, Any], object_text: str, target_name: str) -> None:
    now = datetime.now(UTC).isoformat()
    key = normalize_object(object_text)
    if not key or not target_name:
        return
    row = find_object_mapping(mappings, object_text)
    if row is None:
        rows = mappings.setdefault('objects', [])
        if len(rows) >= MAX_MAPPINGS:
            rows.sort(key=lambda item: str(item.get('updated_at') or ''))
            del rows[0]
        rows.append(
            {
                'id': str(uuid.uuid4()),
                'key': key,
                'object': object_text,
                'target': target_name,
                'created_at': now,
                'updated_at': now,
            }
        )
        return
    row['target'] = target_name
    row['object'] = object_text
    row['updated_at'] = now


def delete_mapping(user_id: str, kind: str, mapping_id: str) -> bool:
    """Forget one mapping (*kind* is one of MAPPING_KINDS); False when unknown."""
    if kind not in MAPPING_KINDS:
        return False
    mappings = load_mappings(user_id)
    rows = mappings[kind]
    kept = [row for row in rows if row.get('id') != mapping_id]
    if len(kept) == len(rows):
        return False
    mappings[kind] = kept
    return save_mappings(user_id, mappings)


# --- Targets ----------------------------------------------------------------------------


def _alias_catalogue(aliases: dict[str, Any], identifier: str) -> tuple[str, str]:
    """The (catalogue, name) an identifier is known by, else the preferred designation."""
    wanted = normalize_object(identifier)
    for catalogue, value in aliases.items():
        if catalogue != 'CommonName' and normalize_object(str(value)) == wanted:
            return catalogue, str(value)
    for catalogue in SKYTONIGHT_PREFERRED_NAME_ORDER:
        if catalogue != 'CommonName' and aliases.get(catalogue):
            return catalogue, str(aliases[catalogue])
    return '', identifier


def resolve_target(identifier: str) -> dict[str, Any] | None:
    """The log-entry identity of *identifier* from the SkyTonight dataset, or None."""
    entry = target_coordinates.lookup_dataset_entry(identifier)
    if not entry:
        return None
    raw_aliases = entry.get('aliases')
    aliases: dict[str, Any] = dict(raw_aliases) if isinstance(raw_aliases, dict) else {}
    catalogue, name = _alias_catalogue(aliases, identifier)
    ra_deg = entry.get('ra_deg')
    dec_deg = entry.get('dec_deg')
    return {
        'name': name,
        'catalogue': catalogue,
        'common_name': str(aliases.get('CommonName') or ''),
        'type': str(entry.get('object_type') or ''),
        'constellation': full_constellation_name(entry.get('constellation')),
        'ra': round(float(ra_deg) / 15.0, 5) if isinstance(ra_deg, (int, float)) else None,
        'dec': round(float(dec_deg), 5) if isinstance(dec_deg, (int, float)) else None,
        'catalogue_group_id': str(entry.get('group_id') or ''),
        'catalogue_aliases': dict(aliases),
    }


def _target_for(object_text: str, mappings: dict[str, Any]) -> tuple[dict[str, Any] | None, bool]:
    """(resolved target, came from a remembered mapping)."""
    remembered = find_object_mapping(mappings, object_text)
    if remembered and remembered.get('target'):
        target = resolve_target(str(remembered['target']))
        if target:
            return target, True
    return resolve_target(object_text), False


# --- Grouping ---------------------------------------------------------------------------


def _largest_stacks(frames: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    """Per filter, the stacked file with the most frames (stacked files are cumulative)."""
    best: dict[str, dict[str, Any]] = {}
    for frame in frames:
        name = frame['filter'] or ''
        if name not in best or (frame['stack_count'] or 0) > (best[name]['stack_count'] or 0):
            best[name] = frame
    return list(best.values())


def _filters_of(frames: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    """Per filter and sub-exposure, the frames of one group that count.

    Unit frames when the group has any, else the largest stack of each filter. A filter
    shot at two sub-exposures gives two rows, so the integration stays exact.
    """
    rows: dict[tuple[str, float | None], dict[str, Any]] = {}
    unit = [frame for frame in frames if not frame['stack_count']]
    if unit:
        for frame in unit:
            exposure = round(frame['exposure'], 3) if frame['exposure'] is not None else None
            key = (frame['filter'] or '', exposure)
            row = rows.setdefault(key, {'filter': key[0], 'frame_count': 0, 'sub_exposure_seconds': exposure})
            row['frame_count'] += 1
    else:
        for frame in _largest_stacks(frames):
            count = int(frame['stack_count'] or 0)
            exposure = frame['exposure']
            if exposure is None and frame['total_exposure'] and count:
                exposure = frame['total_exposure'] / count
            exposure = round(exposure, 3) if exposure is not None else None
            rows[(frame['filter'] or '', exposure)] = {
                'filter': frame['filter'] or '',
                'frame_count': count,
                'sub_exposure_seconds': exposure,
            }
    return sorted(rows.values(), key=lambda item: (item['filter'].lower(), item['sub_exposure_seconds'] or 0))


def _group_integration_minutes(frames: Sequence[dict[str, Any]]) -> float | None:
    """Total exposure of the frames that count, in minutes; None when one is unknown."""
    unit = [frame for frame in frames if not frame['stack_count']]
    if unit:
        if any(frame['exposure'] is None for frame in unit):
            return None
        return round(sum(frame['exposure'] for frame in unit) / 60.0, 2)
    total = 0.0
    for frame in _largest_stacks(frames):
        if frame['total_exposure']:
            total += frame['total_exposure']
        elif frame['exposure'] is not None and frame['stack_count']:
            total += frame['exposure'] * frame['stack_count']
        else:
            return None
    return round(total / 60.0, 2)


def group_frames(raw_frames: Sequence[Any], tz: ZoneInfo) -> tuple[list[dict[str, Any]], dict[str, int]]:
    """Group the browser's records by night, then target, then device.

    Returns (nights, skipped) where each night is ``{date, start, end, groups}`` and
    ``skipped`` counts the calibration, nameless and undated files left out.
    """
    skipped = {'calibration': 0, 'no_object': 0, 'no_date': 0, 'invalid': 0}
    buckets: dict[tuple[str, str, str, str], dict[str, Any]] = {}
    for raw in list(raw_frames)[:MAX_FRAMES]:
        frame = coerce_frame(raw)
        if frame is None:
            skipped['invalid'] += 1
            continue
        if is_calibration(frame['imagetyp']):
            skipped['calibration'] += 1
            continue
        if not frame['object']:
            skipped['no_object'] += 1
            continue
        if frame['date_obs'] is None:
            skipped['no_date'] += 1
            continue
        base, panel = split_panel(frame['object'])
        frame['local'] = local_moment(frame, tz)
        key = (night_of(frame['local']), normalize_object(base), frame['telescop'].lower(), frame['eqmode'])
        bucket = buckets.setdefault(
            key,
            {
                'object': base,
                'telescop': frame['telescop'],
                'instrume': frame['instrume'],
                'eqmode': frame['eqmode'],
                'panels': set(),
                'frames': [],
            },
        )
        if panel:
            bucket['panels'].add(panel)
        bucket['frames'].append(frame)

    nights: dict[str, dict[str, Any]] = {}
    for (date, _object_key, _device, _eqmode), bucket in buckets.items():
        frames = sorted(bucket['frames'], key=lambda item: item['date_obs'])
        filters = _filters_of(frames)
        group = {
            'key': '|'.join((date, _object_key, _device, _eqmode)),
            'object': bucket['object'],
            'panels': len(bucket['panels']),
            'telescop': bucket['telescop'],
            'instrume': bucket['instrume'],
            'eqmode': bucket['eqmode'],
            'stacked': all(frame['stack_count'] for frame in frames),
            'file_count': len(frames),
            'filters': filters,
            'frame_count': sum(row['frame_count'] for row in filters),
            'integration_minutes': _group_integration_minutes(frames),
            'start': frames[0]['date_obs'],
            'end': frames[-1]['date_obs'],
            'start_local': frames[0]['local'],
            'end_local': frames[-1]['local'],
        }
        night = nights.setdefault(date, {'date': date, 'groups': []})
        night['groups'].append(group)

    result = []
    for date in sorted(nights):
        night = nights[date]
        night['groups'].sort(key=lambda item: item['start'])
        first = night['groups'][0]
        last = max(night['groups'], key=lambda item: item['end'])
        night.update(
            start=first['start'], end=last['end'], start_local=first['start_local'], end_local=last['end_local']
        )
        result.append(night)
    return result, skipped


def _hhmm(local: datetime) -> str:
    return local.strftime('%H:%M')


# --- Preview ----------------------------------------------------------------------------


def _session_location_matches(session: dict[str, Any], location: dict[str, Any]) -> bool:
    """Same place as the import: the same preset, else the same typed name, else both
    without a place (what an import with neither stores), so a re-import finds its night."""
    location_id = location.get('location_id')
    if location_id:
        return session.get('location_id') == location_id
    if session.get('location_id'):
        return False
    name = _text(location.get('location_name')).lower()
    return _text(session.get('location_name')).lower() == name


def existing_nights(
    sessions: Sequence[dict[str, Any]], location: dict[str, Any]
) -> dict[str, tuple[dict[str, Any], dict[str, Any]]]:
    """The (session, night) already logged at this place for each date, newest session first."""
    nights: dict[str, tuple[dict[str, Any], dict[str, Any]]] = {}
    for session in sorted(sessions, key=lambda item: str(item.get('updated_at') or ''), reverse=True):
        if not isinstance(session, dict) or not _session_location_matches(session, location):
            continue
        for night in session.get('nights', []):
            if isinstance(night, dict) and isinstance(night.get('date'), str):
                nights.setdefault(night['date'], (session, night))
    return nights


class LoggedEntries:
    """The entries of a session, looked up by night and target.

    Read once for a whole import: comparing each imported target with each entry of its night
    would take minutes on a long log.
    """

    def __init__(self, session: dict[str, Any]) -> None:
        nights = [night for night in session.get('nights', []) if isinstance(night, dict)]
        # An entry without night belongs to the session's first night
        self._first_night_id = observation_sessions.primary_night_id(session) if nights else None
        self._entries: list[dict[str, Any]] = []
        self._positions: dict[tuple[Any, Any], int] = {}
        for entry in session.get('entries', []):
            if isinstance(entry, dict):
                self.add(entry)

    def add(self, entry: dict[str, Any]) -> None:
        night_id = entry.get('night_id') or self._first_night_id
        for key in _target_keys(entry):
            self._positions.setdefault((night_id, key), len(self._entries))
        self._entries.append(entry)

    def find(self, night_id: str, target: dict[str, Any]) -> dict[str, Any] | None:
        """The first entry of that night on the same target, or None."""
        found = [self._positions.get((night_id, key)) for key in _target_keys(target)]
        positions = [position for position in found if position is not None]
        return self._entries[min(positions)] if positions else None


def _target_keys(target: dict[str, Any]) -> set[Any]:
    return wishlist.target_keys(target.get('name'), target.get('catalogue_group_id'), target.get('catalogue_aliases'))


def _entries_of(session: dict[str, Any], known: dict[str, LoggedEntries]) -> LoggedEntries:
    """The entries of *session*, read the first time only (*known* keeps them by session id)."""
    session_id = str(session.get('id'))
    if session_id not in known:
        known[session_id] = LoggedEntries(session)
    return known[session_id]


def _rounded_sub(row: dict[str, Any]) -> float | None:
    sub = row.get('sub_exposure_seconds')
    return round(float(sub), 3) if isinstance(sub, (int, float)) else None


def _filter_label(value: Any) -> str:
    """A row's filter name; frames without a FILTER header are stored as "No filter"."""
    return _text(value, 64) or NO_FILTER_LABEL


def _name_key(row: dict[str, Any]) -> tuple[str, float | None]:
    return _filter_label(row.get('filter')).lower(), _rounded_sub(row)


def _header_key(row: dict[str, Any]) -> tuple[str, float | None] | None:
    """The key of the FITS FILTER value a row was read from, when it was renamed after an
    equipment filter: the name an earlier import of the same files stored."""
    if 'header_filter' not in row:
        return None
    return _filter_label(row.get('header_filter')).lower(), _rounded_sub(row)


def _row_key(row: dict[str, Any]) -> tuple[str, float | None]:
    """Rows match on their equipment filter when they have one, else on the name."""
    filter_id = _text(row.get('filter_id'), 64)
    if filter_id:
        return f'id:{filter_id}', _rounded_sub(row)
    return _name_key(row)


def merge_filter_rows(existing: Sequence[dict[str, Any]], imported: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    """Existing breakdown completed by an import.

    Rows match on filter and sub-exposure; the larger frame count wins, so importing the
    same files twice changes nothing. An imported row linked to an equipment filter also
    completes an unlinked row of the same name, or of its FITS FILTER value
    (``header_filter``), so linking a filter between two imports does not double it.
    """
    rows: dict[tuple[str, float | None], dict[str, Any]] = {}
    order: list[tuple[str, float | None]] = []
    for row in existing:
        if not isinstance(row, dict):
            continue
        key = _row_key(row)
        rows[key] = dict(row)
        order.append(key)
    for row in imported:
        key = _row_key(row)
        current = rows.get(key)
        if current is None and key[0].startswith('id:'):
            # A linked row completes the same filter typed by hand, or imported, without a link
            for other_key in (_name_key(row), _header_key(row)):
                found = rows.get(other_key) if other_key else None
                if found is not None and not found.get('filter_id'):
                    current = found
                    break
        if current is None:
            rows[key] = {
                'filter': _filter_label(row.get('filter')),
                'filter_id': row.get('filter_id') or None,
                'frame_count': row.get('frame_count'),
                'sub_exposure_seconds': row.get('sub_exposure_seconds'),
            }
            order.append(key)
            continue
        if (row.get('frame_count') or 0) > (current.get('frame_count') or 0):
            current['frame_count'] = row.get('frame_count')
        if row.get('filter_id') and not current.get('filter_id'):
            current['filter_id'] = row['filter_id']
    return [rows[key] for key in order]


def build_preview(
    user_id: str,
    raw_frames: Sequence[Any],
    location: dict[str, Any],
    timezone_name: str,
    combinations: Sequence[dict[str, Any]],
    equipment_filters: Sequence[dict[str, Any]] = (),
) -> dict[str, Any]:
    """The reviewable import: nights, groups with their resolved target, suggested
    combination and equipment filters, and what an already-logged night would gain.

    Raises ``ImportError_`` when the files make a larger import than ``check_size`` accepts.
    """
    tz = timezone_for(timezone_name)
    nights, skipped = group_frames(raw_frames, tz)
    check_size(nights)
    mappings = load_mappings(user_id)
    logged_nights = existing_nights(observation_sessions.get_user_sessions(user_id), location)
    logged_entries: dict[str, LoggedEntries] = {}
    combination_ids = {str(item.get('id')) for item in combinations if isinstance(item, dict)}

    out_nights = []
    for night in nights:
        existing = logged_nights.get(night['date'])
        entries = _entries_of(existing[0], logged_entries) if existing else None
        groups = []
        for group in night['groups']:
            target, remembered = _target_for(group['object'], mappings)
            mapping = find_equipment_mapping(mappings, group['telescop'], group['eqmode'])
            suggested = mapping.get('combination_id') if mapping else None
            if suggested not in combination_ids:
                suggested = None
            existing_entry = None
            if existing and entries and target:
                found = entries.find(existing[1]['id'], target)
                if found:
                    existing_entry = {
                        'entry_id': found.get('id'),
                        'frame_count': found.get('frame_count'),
                        'filter_breakdown': found.get('filter_breakdown') or [],
                    }
            groups.append(
                {
                    'key': group['key'],
                    'object': group['object'],
                    'panels': group['panels'],
                    'telescop': group['telescop'],
                    'instrume': group['instrume'],
                    'eqmode': group['eqmode'],
                    'stacked': group['stacked'],
                    'file_count': group['file_count'],
                    'filters': [
                        {
                            **row,
                            **dict(
                                zip(
                                    ('filter_id', 'filter_remembered'),
                                    suggest_filter(mappings, group['telescop'], row['filter'], equipment_filters),
                                    strict=True,
                                )
                            ),
                        }
                        for row in group['filters']
                    ],
                    'frame_count': group['frame_count'],
                    'integration_minutes': group['integration_minutes'],
                    'start_time': _hhmm(group['start_local']),
                    'end_time': _hhmm(group['end_local']),
                    'target': target,
                    'target_remembered': remembered,
                    'combination_id': suggested,
                    'equipment_remembered': bool(mapping and suggested),
                    'existing_entry': existing_entry,
                }
            )
        out_nights.append(
            {
                'date': night['date'],
                'start_time': _hhmm(night['start_local']),
                'end_time': _hhmm(night['end_local']),
                'existing_session_id': existing[0].get('id') if existing else None,
                'existing_night_id': existing[1].get('id') if existing else None,
                'groups': groups,
            }
        )
    return {'nights': out_nights, 'skipped': skipped, 'timezone': str(tz.key)}


# --- Apply ------------------------------------------------------------------------------


def _entry_payload(group: dict[str, Any], target: dict[str, Any], night_id: str) -> dict[str, Any]:
    notes = ''
    panels = group.get('panels') or 0
    if panels > 1:
        notes = f'Mosaic: {panels} panels'
    return {
        'night_id': night_id,
        'name': target['name'],
        'catalogue': target.get('catalogue') or '',
        'type': target.get('type') or '',
        'constellation': target.get('constellation') or '',
        'ra': target.get('ra'),
        'dec': target.get('dec'),
        'catalogue_group_id': target.get('catalogue_group_id') or '',
        'catalogue_aliases': target.get('catalogue_aliases') or {},
        'filter_breakdown': [
            {
                'filter': row.get('filter') or NO_FILTER_LABEL,
                'filter_id': row.get('filter_id') or None,
                'frame_count': row.get('frame_count'),
                'sub_exposure_seconds': row.get('sub_exposure_seconds'),
            }
            for row in group.get('filters', [])
        ],
        'frame_count': group.get('frame_count'),
        'integration_minutes': group.get('integration_minutes'),
        'notes': notes,
    }


def _has_named_filter(group: dict[str, Any]) -> bool:
    return any(row.get('filter') for row in group.get('filters', []))


def _frame_count(value: Any) -> int | None:
    number = _number(value, STACK_MAX)
    return int(number) if number is not None else None


def clean_group_numbers(group: dict[str, Any]) -> dict[str, Any]:
    """A reviewed group's counts and exposures, bounded like a header record's.

    They come back from the browser after review: a value that is not a number in range
    becomes None. The totals are derived from the rows whenever the rows allow it.
    """
    rows = []
    for row in group.get('filters') or []:
        if not isinstance(row, dict):
            continue
        rows.append(
            {
                **row,
                'frame_count': _frame_count(row.get('frame_count')),
                'sub_exposure_seconds': _number(row.get('sub_exposure_seconds'), EXPOSURE_MAX_SECONDS) or None,
            }
        )
    frame_count = _frame_count(group.get('frame_count'))
    integration = _number(group.get('integration_minutes'), STACK_MAX * EXPOSURE_MAX_SECONDS / 60)
    if rows:
        frame_count = sum(row['frame_count'] or 0 for row in rows)
        if all(row['frame_count'] and row['sub_exposure_seconds'] for row in rows):
            integration = round(sum(row['frame_count'] * row['sub_exposure_seconds'] for row in rows) / 60.0, 2)
    return {**group, 'filters': rows, 'frame_count': frame_count, 'integration_minutes': integration}


def _rows_complete(group: dict[str, Any]) -> bool:
    """Every row has a sub-exposure: only then can the group be kept as a breakdown, whose
    rows need one (a row without would be dropped, its frames with it)."""
    return all(row.get('sub_exposure_seconds') for row in group.get('filters', []))


def _common_sub_exposure(group: dict[str, Any]) -> float | None:
    """The group's sub-exposure when every frame shares it, else None."""
    subs = {row.get('sub_exposure_seconds') for row in group.get('filters', [])}
    return subs.pop() if len(subs) == 1 else None


def _frames_without_exposure(group: dict[str, Any]) -> int:
    return sum(row.get('frame_count') or 0 for row in group.get('filters', []) if not row.get('sub_exposure_seconds'))


def _complete_rows(group: dict[str, Any]) -> list[dict[str, Any]]:
    return [row for row in group.get('filters', []) if row.get('sub_exposure_seconds')]


def _set_plain_totals(entry: dict[str, Any], group: dict[str, Any]) -> None:
    entry['frame_count'] = group.get('frame_count')
    entry['integration_minutes'] = group.get('integration_minutes')
    entry['sub_exposure_seconds'] = _common_sub_exposure(group)


def apply_import(
    user_id: str,
    username: str,
    nights: Sequence[dict[str, Any]],
    session_fields: dict[str, Any],
    link_project: Callable[[dict[str, Any]], str | None] | None = None,
    moon_for: Callable[[str], float | None] | None = None,
) -> dict[str, Any]:
    """Write a reviewed import to the Observation Log.

    *nights* is the preview's list after review: each group carries the chosen
    ``target`` (resolved identity, or None to leave it out), ``combination_id`` and
    ``combination_name`` (already checked by the caller) and ``include``.
    *session_fields* are the new session's resolved location and equipment; an entry on
    another combination than its session's keeps its own. Nights already logged at this place are
    completed in their session; the other nights go into one new session.

    *moon_for* gives the Moon illumination of a date, stamped on each night the import adds.

    Returns ``{'session_ids', 'created_entries', 'updated_entries', 'frames_without_exposure',
    'touched'}`` where ``touched`` lists ``(session_id, entry_id)`` for the caller's Astrodex
    link and ``frames_without_exposure`` counts the frames an existing per-filter breakdown
    could not take (their sub-exposure is unknown).
    """
    data = observation_sessions.load_user_sessions(user_id, username)
    sessions = [item for item in data.get('sessions', []) if isinstance(item, dict)]
    by_id = {str(item.get('id')): item for item in sessions}
    created = 0
    updated = 0
    touched: list[tuple[str, str]] = []
    left_out = 0
    new_session: dict[str, Any] | None = None
    session_ids: list[str] = []
    logged_entries: dict[str, LoggedEntries] = {}

    for night in nights:
        stored_night: dict[str, Any] | None = None
        groups = [
            clean_group_numbers(group)
            for group in night.get('groups', [])
            if group.get('include', True) and group.get('target')
        ]
        if not groups:
            continue
        date = _text(night.get('date'), 32)
        if not date:
            continue
        session: dict[str, Any] | None = by_id.get(str(night.get('existing_session_id') or ''))
        if session is not None:
            stored_night = observation_sessions.get_night(session, str(night.get('existing_night_id') or ''))
        if session is None or stored_night is None:
            if new_session is None:
                created_session = observation_sessions.new_session_record({'date': date, **session_fields})
                if created_session is None:  # pragma: no cover - date checked above
                    continue
                new_session = created_session
                data.setdefault('sessions', []).append(new_session)
                by_id[new_session['id']] = new_session
                stored_night = new_session['nights'][0]
            else:
                stored_night = observation_sessions.find_or_create_night(new_session, date)
            session = new_session
            if stored_night is None:  # pragma: no cover - the night was just found or added
                continue
            stored_night['start_time'] = stored_night.get('start_time') or night.get('start_time')
            stored_night['end_time'] = stored_night.get('end_time') or night.get('end_time')
            if moon_for is not None and stored_night.get('moon_illumination_percent') is None:
                stored_night['moon_illumination_percent'] = moon_for(date)
        if session is None or stored_night is None:  # pragma: no cover - set on every branch above
            continue
        if session['id'] not in session_ids:
            session_ids.append(session['id'])
        entries = _entries_of(session, logged_entries)

        for group in groups:
            target = group['target']
            combination_id = _text(group.get('combination_id'), 80) or None
            existing = entries.find(stored_night['id'], target)
            if existing is not None:
                typed_by_hand = not existing.get('filter_breakdown') and (existing.get('frame_count') or 0) > (
                    group.get('frame_count') or 0
                )
                if typed_by_hand:
                    # Totals typed by hand above what the files hold: left as they are
                    pass
                elif existing.get('filter_breakdown'):
                    # A row without sub-exposure cannot join a breakdown: counted, reported
                    merged = merge_filter_rows(existing['filter_breakdown'], _complete_rows(group))
                    existing['filter_breakdown'] = observation_sessions.coerce_filter_breakdown(merged)
                    observation_sessions.apply_filter_breakdown_totals(existing)
                    left_out += _frames_without_exposure(group)
                elif _has_named_filter(group) and _rows_complete(group):
                    merged = merge_filter_rows([], group.get('filters', []))
                    existing['filter_breakdown'] = observation_sessions.coerce_filter_breakdown(merged)
                    observation_sessions.apply_filter_breakdown_totals(existing)
                elif (group.get('frame_count') or 0) > (existing.get('frame_count') or 0):
                    _set_plain_totals(existing, group)
                existing['updated_at'] = datetime.now(UTC).isoformat()
                updated += 1
                touched.append((session['id'], str(existing.get('id'))))
                continue
            payload = _entry_payload(group, target, stored_night['id'])
            if not _has_named_filter(group) or not _rows_complete(group):
                # Only an unnamed filter (no one-row breakdown), or frames of unknown
                # sub-exposure (a breakdown would drop them): plain totals
                payload['filter_breakdown'] = []
                payload['sub_exposure_seconds'] = _common_sub_exposure(group)
            if combination_id and combination_id != session.get('combination_id'):
                payload['combination_id'] = combination_id
                payload['combination_name'] = group.get('combination_name')
            entry = observation_sessions.build_entry(payload)
            if link_project is not None and not entry.get('project_id'):
                entry['project_id'] = link_project(entry)
            session.setdefault('entries', []).append(entry)
            entries.add(entry)
            created += 1
            touched.append((session['id'], entry['id']))
        session['updated_at'] = datetime.now(UTC).isoformat()

    if not touched:
        raise ImportError_('nothing_to_import')
    if not observation_sessions.save_user_sessions(user_id, data, username=username):
        raise ImportError_('save_failed')
    return {
        'session_ids': session_ids,
        'created_entries': created,
        'updated_entries': updated,
        'frames_without_exposure': left_out,
        'touched': touched,
    }
