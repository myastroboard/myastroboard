"""
Astrodex Module - Pokédex-style collection system for astrophotography objects
Manages user collections of celestial objects they have photographed
"""

import copy
import os
import re
import secrets
import uuid
from collections.abc import Iterable, Sequence
from datetime import UTC, datetime
from typing import Any

from db import documents, queries
from observation import catalogue_aliases
from observation.record_fields import clean_used_components
from skytonight import skytonight_targets
from utils.constants import DATA_DIR
from utils.constellation_names import IAU_CONSTELLATIONS
from utils.json_values import finite_number, text_error, text_or_empty
from utils.logging_config import get_logger
from utils.user_data import file_account_id

logger = get_logger(__name__)

# Astrodex directory: holds the pictures (images/); the per-user collections are in the database
ASTRODEX_DIR = os.path.join(DATA_DIR, 'astrodex')
ASTRODEX_IMAGES_DIR = os.path.join(ASTRODEX_DIR, 'images')
# user_documents kind of the per-user astrodex
ASTRODEX_KIND = 'astrodex'

# Default image for items without pictures
DEFAULT_IMAGE = 'default_astro_object.png'

TRANSIENT_ITEM_FIELDS = {'catalogue_aliases', 'catalogue_group_id'}
UNUSED_ITEM_FIELDS = {'ra', 'dec', 'magnitude', 'size'}

# The upload route names a picture <user_id>_<uuid4>.<extension>. The first uploads, before
# accounts had a UUID, started with the login name instead.
_UUID_PATTERN = r'[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}'
# Name of a picture on its owner's public page. Present only while the picture is public, and drawn
# again each time it becomes so: an address that was withdrawn never works again.
PUBLIC_ID_FIELD = 'public_id'
_PUBLIC_ID = re.compile(r'[0-9a-f]{16}')
_UPLOAD_SUFFIX = re.compile(rf'_{_UUID_PATTERN}\.(?:png|jpg|jpeg|gif|webp)')

MAX_EXTERNAL_ALIASES = 20
MAX_EXTERNAL_ALIAS_STRING_LENGTH = 80

# Longest name read for catalogue identifiers ("M 31 (Andromeda)"), and longest name stored
MAX_NAME_LENGTH = 200
MAX_NOTES_LENGTH = 50_000
# Text fields and their longest value, checked on write (item_text_error, picture_text_error)
_ITEM_TEXT_LIMITS = {
    'name': MAX_NAME_LENGTH,
    'type': 80,
    'catalogue': 80,
    'constellation': 80,
    'notes': MAX_NOTES_LENGTH,
}
_PICTURE_TEXT_LIMITS = {
    'date': 64,
    'device': 1000,
    'filters': 1000,
    'iso': 100,
    'notes': MAX_NOTES_LENGTH,
    'location_id': 80,
    'location_name': 200,
    'combination_id': 80,
}
# Set by the server; read back as texts like the fields above
_ITEM_SERVER_TEXTS = ('id', 'created_at', 'updated_at')
_PICTURE_SERVER_TEXTS = (
    'id',
    'filename',
    'created_at',
    'enhanced_by',
    'enhanced_at',
    'enhanced_from_picture_id',
    'enhanced_source_version',
)
_PICTURE_COORDINATES = {'latitude': (-90, 90), 'longitude': (-180, 180), 'elevation': (-20_000, 20_000)}
_PICTURE_FIGURES = ('exposition_time', 'frames', 'integration_minutes', 'rating')
_PICTURE_OBJECTS = ('combination_used_components', 'enhanced_parameters')


def item_text_error(data: dict[str, Any]) -> str | None:
    """Why the text fields a client sent for an item cannot be stored, or None."""
    return text_error(data, _ITEM_TEXT_LIMITS)


def picture_text_error(data: dict[str, Any]) -> str | None:
    """Why the text fields a client sent for a picture cannot be stored, or None."""
    limits = _PICTURE_TEXT_LIMITS
    if _is_iso_number(data):
        limits = {field: length for field, length in limits.items() if field != 'iso'}
    return text_error(data, limits)


def _is_iso_number(picture: dict[str, Any]) -> bool:
    """Whether the ISO is given as a number: a client may send 800 where the form sends "800"."""
    return not isinstance(picture.get('iso'), str) and finite_number(picture.get('iso')) is not None


def _texts_as_text(record: dict[str, Any], fields: Iterable[str]) -> None:
    """Make the present, non-null ``fields`` strings (a stored list or object reads as empty)."""
    for field in fields:
        value = record.get(field)
        if value is not None and not isinstance(value, str):
            record[field] = text_or_empty(value)


def _shorten_texts(record: dict[str, Any], limits: dict[str, int]) -> None:
    for field, max_length in limits.items():
        value = record.get(field)
        if isinstance(value, str) and len(value) > max_length:
            record[field] = value[:max_length]


def _clean_picture(picture: dict[str, Any]) -> dict[str, Any]:
    """Give each field of a picture its type, in place: pictures of all members are shown, sorted
    and grouped together, so one odd value must cost its own field only."""
    texts = [field for field in _PICTURE_TEXT_LIMITS if field != 'iso' or not _is_iso_number(picture)]
    _texts_as_text(picture, texts)
    _texts_as_text(picture, _PICTURE_SERVER_TEXTS)
    for field, (minimum, maximum) in _PICTURE_COORDINATES.items():
        if picture.get(field) is not None:
            picture[field] = finite_number(picture[field], minimum, maximum)
    for field in _PICTURE_FIGURES:
        # A text stays: pictures from before 1.3 carry a free-text exposure
        if picture.get(field) is not None and not isinstance(picture[field], (int, float, str)):
            picture[field] = None
    for field in _PICTURE_OBJECTS:
        if picture.get(field) is not None and not isinstance(picture[field], dict):
            picture[field] = None
    if PUBLIC_ID_FIELD in picture and not is_public_id(picture[PUBLIC_ID_FIELD]):
        del picture[PUBLIC_ID_FIELD]
    return picture


def is_public_id(value: Any) -> bool:
    """Whether ``value`` has the form of the name of a public picture."""
    return isinstance(value, str) and _PUBLIC_ID.fullmatch(value) is not None


def _clean_item(item: dict[str, Any]) -> dict[str, Any]:
    """Give each field of an item its type, in place (see :func:`_clean_picture`)."""
    item.setdefault('id', '')
    item.setdefault('name', '')
    for field in ('id', 'name'):
        item[field] = text_or_empty(item[field])
    _texts_as_text(item, _ITEM_TEXT_LIMITS)
    _texts_as_text(item, _ITEM_SERVER_TEXTS)
    if 'external_aliases' in item:
        item['external_aliases'] = _sanitize_external_aliases(item['external_aliases'])
    pictures = item.get('pictures')
    item['pictures'] = (
        [_clean_picture(picture) for picture in pictures if isinstance(picture, dict)]
        if isinstance(pictures, list)
        else []
    )
    return item


def _clean_items(items: Any) -> list[dict[str, Any]]:
    """The stored items, each one usable (see :func:`_clean_item`)."""
    return [_clean_item(item) for item in items if isinstance(item, dict)] if isinstance(items, list) else []


def _sanitize_external_aliases(value: str | dict[str, Any] | None) -> dict[str, str]:
    """Validate/clean a client-supplied external_aliases mapping (catalogue key -> name).

    Persists SIMBAD-derived alternate names (CommonName, HD, HIP, SAO, TYC, …) captured
    at add-time for objects resolved via the Astrodex catalogue-lookup SIMBAD fallback -
    mainly stars, which aren't in the local SkyTonight DSO dataset and so never get a
    catalogue_aliases entry from it. See enrich_item_with_catalogue_aliases().
    """
    if not isinstance(value, dict):
        return {}
    cleaned: dict[str, str] = {}
    for key, val in value.items():
        if len(cleaned) >= MAX_EXTERNAL_ALIASES:
            break
        if not isinstance(key, str) or not isinstance(val, str):
            continue
        key = key.strip()[:40]
        val = val.strip()[:MAX_EXTERNAL_ALIAS_STRING_LENGTH]
        if key and val:
            cleaned[key] = val
    return cleaned


def _normalize_name(name: str) -> str:
    """Normalize names for resilient comparisons."""
    return skytonight_targets.normalize_object_name(name)


def _strip_parenthesized_text(value: str) -> str:
    """Remove parenthesized segments using a linear scan."""
    result_chars: list[str] = []
    depth = 0

    for char in value:
        if char == '(':
            depth += 1
            continue
        if char == ')' and depth > 0:
            depth -= 1
            continue
        if depth == 0:
            result_chars.append(char)

    return ''.join(result_chars)


def _normalize_whitespace(value: str) -> str:
    """Collapse whitespace to single spaces without regex."""
    return ' '.join(str(value).split())


def _extract_name_candidates(name: str) -> list[str]:
    """Extract likely catalogue identifier candidates from a raw target label."""
    raw = str(name or '')[:MAX_NAME_LENGTH].strip()
    if not raw:
        return []

    candidates: list[str] = [raw]

    no_parentheses = _normalize_whitespace(_strip_parenthesized_text(raw))
    if no_parentheses and no_parentheses not in candidates:
        candidates.append(no_parentheses)

    identifier_patterns = [
        r'\bM\s*\d+\b',
        r'\bNGC\s*\d+[A-Z]?\b',
        r'\bIC\s*\d+[A-Z]?\b',
        r'\bLBN\s*\d+\b',
        r'\bLDN\s*\d+\b',
        r'\bARP\s*\d+\b',
        r'\bABELL\s*\d+\b',
        r'\bBARNARD\s*\d+\b',
        r'\bVDB\s*\d+\b',
        r'\bSH2[-\s]?\d+\b',
    ]

    for pattern in identifier_patterns:
        for match in re.findall(pattern, raw, flags=re.IGNORECASE):
            match_value = _normalize_whitespace(str(match))
            if match_value and match_value not in candidates:
                candidates.append(match_value)

    return candidates


def _get_alias_for_catalogue(aliases: dict[str, str], catalogue: str) -> str:
    """Return alias name for a catalogue using case-insensitive key lookup."""
    if not catalogue or not isinstance(aliases, dict):
        return ''

    direct = aliases.get(catalogue)
    if direct:
        return str(direct)

    catalogue_normalized = str(catalogue).strip().lower()
    for key, value in aliases.items():
        if str(key).strip().lower() == catalogue_normalized:
            return str(value or '')

    return ''


def _get_alias_metadata(catalogue: str, object_name: str) -> tuple[str, dict[str, str]]:
    """Get aliases group metadata from the SkyTonight target resolver."""
    if not catalogue or not object_name:
        return '', {}

    entry = skytonight_targets.get_lookup_entry(catalogue, object_name)
    if not entry:
        return '', {}

    group_id = str(entry.get('group_id', '') or '')
    aliases = entry.get('aliases', {})
    if not isinstance(aliases, dict):
        aliases = {}

    return group_id, aliases


def _get_item_alias_metadata(item: dict[str, Any]) -> tuple[str, dict[str, str]]:
    """Get item aliases metadata from current aliases table (no persisted cache)."""
    inferred_group_id, inferred_aliases = _get_alias_metadata(item.get('catalogue', ''), item.get('name', ''))
    if inferred_aliases:
        return inferred_group_id, inferred_aliases

    return '', {}


def _sanitize_item_for_persistence(item: dict[str, Any]) -> None:
    """Remove transient and unused fields from a persisted astrodex item."""
    if not isinstance(item, dict):
        return

    for field_name in TRANSIENT_ITEM_FIELDS | UNUSED_ITEM_FIELDS:
        item.pop(field_name, None)


def _sanitize_astrodex_for_persistence(astrodex_data: dict[str, Any]) -> None:
    """Normalize astrodex payload before writing to disk."""
    if not isinstance(astrodex_data, dict):
        return

    items = astrodex_data.get('items', [])
    if not isinstance(items, list):
        return

    for item in items:
        _sanitize_item_for_persistence(item)


def _get_item_merge_key(item: dict[str, Any]) -> str:
    """Build a stable merge key for an astrodex item (aliases group first)."""
    group_id, aliases = _get_item_alias_metadata(item)
    if group_id:
        return f"group:{group_id.lower()}"

    alias_names = {_normalize_name(alias_name) for alias_name in aliases.values() if alias_name}
    alias_names.discard('')
    if alias_names:
        return f"alias:{sorted(alias_names)[0]}"

    normalized_name = _normalize_name(item.get('name', ''))
    if normalized_name:
        return f"name:{normalized_name}"

    return f"id:{item.get('id', '')}"


def _attach_picture_owner_metadata(
    item: dict[str, Any], owner_user_id: str, owner_username: str, current_user_id: str
) -> None:
    """Attach ownership metadata to all pictures of an item for UI permissions."""
    pictures = item.get('pictures', [])
    if not isinstance(pictures, list):
        item['pictures'] = []
        return

    for picture in pictures:
        if not isinstance(picture, dict):
            continue
        picture['owner_user_id'] = owner_user_id
        picture['owner_username'] = owner_username
        picture['is_owned_by_current_user'] = owner_user_id == current_user_id


_OWNER_FIELDS = ('owner_user_id', 'owner_username', 'is_owned_by_current_user')
# What the other members see of an item and of a picture. Everything else stays with its owner: the
# notes, the coordinates (for a "home" preset, their address), the id of their location,
# and any field added later until it is listed here. The *name* of the location is shown.
_SHARED_ITEM_FIELDS = (
    'id',
    'name',
    'type',
    'catalogue',
    'constellation',
    'created_at',
    'updated_at',
    'external_aliases',
    'catalogue_aliases',
    'catalogue_group_id',
    *_OWNER_FIELDS,
)
_SHARED_PICTURE_FIELDS = (
    'id',
    'filename',
    'date',
    'exposition_time',
    'device',
    'filters',
    'iso',
    'frames',
    'integration_minutes',
    'location_name',
    'combination_id',
    'rating',
    'is_main',
    'created_at',
    'enhanced_by',
    'enhanced_at',
    *_OWNER_FIELDS,
)


def _only(record: dict[str, Any], names: tuple[str, ...]) -> dict[str, Any]:
    return {name: copy.deepcopy(record[name]) for name in names if name in record}


def _build_stats_from_items(items: list[dict[str, Any]]) -> dict[str, Any]:
    """Build astrodex stats from an arbitrary visible items list."""
    total_items = len(items)
    items_with_pictures = sum(1 for item in items if item.get('pictures'))
    total_pictures = sum(len(item.get('pictures', [])) for item in items)

    types_count: dict[str, int] = {}
    for item in items:
        item_type = str(item.get('type') or 'Unknown')
        types_count[item_type] = types_count.get(item_type, 0) + 1

    return {
        'total_items': total_items,
        'items_with_pictures': items_with_pictures,
        'items_without_pictures': total_items - items_with_pictures,
        'total_pictures': total_pictures,
        'types': types_count,
    }


def load_all_users_astrodex(usernames_by_id: dict[str, str] | None = None) -> list[dict[str, Any]]:
    """Load astrodex collections for all users that have one."""
    usernames_by_id = usernames_by_id or {}

    collections: list[dict[str, Any]] = []
    for user_id, _doc_key, data in documents.list_documents(ASTRODEX_KIND):
        if not isinstance(data, dict):
            continue
        username = usernames_by_id.get(user_id)
        collections.append(
            {
                'user_id': user_id,
                'username': username or data.get('username') or 'unknown',
                'created_at': data.get('created_at'),
                'updated_at': data.get('updated_at'),
                'items': _clean_items(data.get('items')),
            }
        )

    return collections


def get_visible_astrodex(
    current_user_id: str,
    current_username: str | None = None,
    private_mode: bool = False,
    usernames_by_id: dict[str, str] | None = None,
) -> dict[str, Any]:
    """
    Return astrodex payload visible to current user.

    private_mode=True -> only current user's astrodex.
    private_mode=False -> merged view across users, grouped by aliases/name.
    """
    current_user = load_user_astrodex(current_user_id, current_username)
    own_items = current_user.get('items', []) if isinstance(current_user.get('items', []), list) else []

    if private_mode:
        visible_items: list[dict[str, Any]] = []
        for raw_item in own_items:
            item = copy.deepcopy(raw_item)
            enrich_item_with_catalogue_aliases(item)
            item['owner_user_id'] = current_user_id
            item['owner_username'] = current_user.get('username', current_username or 'unknown')
            item['is_owned_by_current_user'] = True
            _attach_picture_owner_metadata(item, current_user_id, item['owner_username'], current_user_id)
            item['own_pictures'] = copy.deepcopy(item.get('pictures', []))
            item['own_pictures_count'] = len(item['own_pictures'])
            item['total_pictures'] = len(item.get('pictures', []))
            visible_items.append(item)

        return {
            'items': visible_items,
            'stats': _build_stats_from_items(visible_items),
            'created_at': current_user.get('created_at'),
            'updated_at': current_user.get('updated_at'),
            'private_mode': True,
        }

    usernames_by_id = usernames_by_id or {}
    all_collections = load_all_users_astrodex(usernames_by_id)

    grouped: dict[str, list[dict[str, Any]]] = {}

    for collection in all_collections:
        owner_user_id = collection.get('user_id', '')
        owner_username = collection.get('username', 'unknown')
        for raw_item in collection.get('items', []):
            try:
                item = copy.deepcopy(raw_item)
                enrich_item_with_catalogue_aliases(item)
                item['owner_user_id'] = owner_user_id
                item['owner_username'] = owner_username
                item['is_owned_by_current_user'] = owner_user_id == current_user_id
                _attach_picture_owner_metadata(item, owner_user_id, owner_username, current_user_id)
                merge_key = _get_item_merge_key(item)
            except Exception as error:
                # Everyone opens this view: an item that cannot be read is left out, not the page
                logger.error(
                    f'Astrodex item of user {owner_user_id} left out of the shared view ({type(error).__name__})'
                )
                continue
            grouped.setdefault(merge_key, []).append(item)

    merged_items: list[dict[str, Any]] = []
    for source_items in grouped.values():
        own_item = next((item for item in source_items if item.get('owner_user_id') == current_user_id), None)
        merged_item = copy.deepcopy(own_item) if own_item else _only(source_items[0], _SHARED_ITEM_FIELDS)
        merged_item['is_owned_by_current_user'] = own_item is not None

        merged_pictures: list[dict[str, Any]] = []
        seen_picture_keys = set()
        for source_item in source_items:
            for picture in source_item.get('pictures', []):
                picture_key = (
                    str(picture.get('owner_user_id', source_item.get('owner_user_id', ''))),
                    str(picture.get('id', '')),
                    str(picture.get('filename', '')),
                )
                if picture_key in seen_picture_keys:
                    continue
                seen_picture_keys.add(picture_key)
                is_own = picture.get('is_owned_by_current_user')
                merged_pictures.append(copy.deepcopy(picture) if is_own else _only(picture, _SHARED_PICTURE_FIELDS))

        own_pictures = copy.deepcopy(own_item.get('pictures', [])) if own_item else []

        merged_item['pictures'] = merged_pictures
        merged_item['own_pictures'] = own_pictures
        merged_item['own_pictures_count'] = len(own_pictures)
        merged_item['total_pictures'] = len(merged_pictures)
        merged_item['shared_owner_usernames'] = sorted(
            {str(item.get('owner_username') or 'unknown') for item in source_items}
        )

        merged_items.append(merged_item)

    merged_items.sort(key=lambda item: _normalize_name(item.get('name', '')) or item.get('name', '').lower())

    return {
        'items': merged_items,
        'stats': _build_stats_from_items(merged_items),
        'created_at': current_user.get('created_at'),
        'updated_at': current_user.get('updated_at'),
        'private_mode': False,
    }


def get_astrodex_map_points(
    current_user_id: str,
    current_username: str | None = None,
    map_private: bool = False,
    usernames_by_id: dict[str, str] | None = None,
) -> dict[str, Any]:
    """
    Return a flat list of geotagged Astrodex pictures for the Photo Map view.

    map_private=True -> only current user's own geotagged pictures.
    map_private=False -> geotagged pictures from every user, WITH real coordinates.

    The coordinates are there on purpose, unlike in get_visible_astrodex(): on the
    map they are governed entirely by the dedicated `map_private` config flag
    (independent from the general astrodex `private` flag), per product decision -
    this app targets small trusted deployments (family/astro-club), not public
    multi-tenant use. Do not "fix" this by removing them.
    """
    if map_private:
        collections = [
            {
                'user_id': current_user_id,
                'username': current_username or 'unknown',
                'items': load_user_astrodex(current_user_id, current_username).get('items', []),
            }
        ]
    else:
        collections = load_all_users_astrodex(usernames_by_id or {})

    points: list[dict[str, Any]] = []
    total_without_location = 0

    for collection in collections:
        owner_user_id = collection.get('user_id', '')
        owner_username = collection.get('username', 'unknown')
        for item in collection.get('items', []):
            item_name = item.get('name', '')
            item_id = item.get('id', '')
            for picture in item.get('pictures', []):
                latitude = picture.get('latitude')
                longitude = picture.get('longitude')
                if latitude is None or longitude is None:
                    total_without_location += 1
                    continue
                points.append(
                    {
                        'id': picture.get('id', ''),
                        'item_id': item_id,
                        'item_name': item_name,
                        'filename': picture.get('filename', ''),
                        'date': picture.get('date'),
                        'latitude': latitude,
                        'longitude': longitude,
                        'location_name': picture.get('location_name'),
                        'owner_user_id': owner_user_id,
                        'owner_username': owner_username,
                        'is_owned_by_current_user': owner_user_id == current_user_id,
                    }
                )

    return {
        'points': points,
        'total_geotagged': len(points),
        'total_without_location': total_without_location,
        'map_private': map_private,
    }


def can_user_view_image(
    user_id: str, filename: str, private_mode: bool, usernames_by_id: dict[str, str] | None = None
) -> bool:
    """Check if user can access an astrodex image according to privacy mode."""
    if not filename:
        return False

    if private_mode and not owns_picture_file(user_id, filename):
        return False
    return queries.astrodex_picture_exists(filename, user_id if private_mode else None)


def ensure_astrodex_directories():
    """Ensure astrodex directories exist"""
    os.makedirs(ASTRODEX_DIR, exist_ok=True)
    os.makedirs(ASTRODEX_IMAGES_DIR, exist_ok=True)


def _empty_astrodex(user_id: str, username: str | None) -> dict[str, Any]:
    return {
        'user_id': user_id,
        'username': username or 'unknown',
        'created_at': datetime.now(UTC).isoformat(),
        'items': [],
    }


def load_user_astrodex(user_id: str, username: str | None = None) -> dict[str, Any]:
    """Load a user's astrodex data using user UUID

    Args:
        user_id: User's UUID
        username: Optional username for metadata
    """
    try:
        data = documents.get_document(user_id, ASTRODEX_KIND)
    except Exception as e:
        logger.error(f"Error loading astrodex for user {user_id}: {e}")
        return _empty_astrodex(user_id, username)

    if not isinstance(data, dict) or not isinstance(data.get('items'), list):
        if data is not None:
            logger.error(f"Stored astrodex of user {user_id} is malformed; starting from an empty one")
        return _empty_astrodex(user_id, username)
    data['items'] = _clean_items(data['items'])

    if username and data.get('username') != username:
        data['username'] = username
        data['user_id'] = user_id
        save_user_astrodex(user_id, data, username=username)
    return data


def validate_astrodex_data(data: list[int] | dict[str, Any]) -> tuple[bool, str]:
    """
    Validate an astrodex document before it is stored

    Returns:
        Tuple of (is_valid, error_message)
    """
    if not isinstance(data, dict):
        return False, "JSON root is not a dictionary"

    if 'username' not in data:
        return False, "Missing 'username' field"

    if 'items' not in data or not isinstance(data['items'], list):
        return False, "Missing or invalid 'items' field"

    # Validate each item has required fields
    for idx, item in enumerate(data['items']):
        if not isinstance(item, dict):
            return False, f"Item {idx} is not a dictionary"
        if 'id' not in item:
            return False, f"Item {idx} missing 'id' field"
        if 'name' not in item:
            return False, f"Item {idx} missing 'name' field"

    return True, ""


def save_user_astrodex(user_id: str, astrodex_data: dict[str, Any], username: str | None = None) -> bool:
    """
    Validate and store a user's astrodex data (one transaction, so nothing half-written)

    Args:
        user_id: User's UUID
        astrodex_data: Astrodex data to save

    Returns:
        True on success, False on failure
    """
    try:
        astrodex_data['updated_at'] = datetime.now(UTC).isoformat()
        astrodex_data['user_id'] = user_id
        if username:
            astrodex_data['username'] = username

        _sanitize_astrodex_for_persistence(astrodex_data)

        is_valid, error_msg = validate_astrodex_data(astrodex_data)
        if not is_valid:
            raise ValueError(f"Astrodex validation failed: {error_msg}")

        documents.put_document(user_id, ASTRODEX_KIND, astrodex_data)
        logger.info(f"Successfully saved astrodex for user {user_id}")
        return True

    except Exception as e:
        logger.error(f"Error saving astrodex for user {user_id}: {e}")
        return False


def create_astrodex_item(user_id: str, item_data: dict[str, Any], username: str | None = None) -> dict[str, Any] | None:
    """
    Create a new item in user's astrodex

    Args:
        user_id: User's UUID
        item_data: Dictionary containing item information:
            - name: Object name (required)
            - type: Object type (galaxy, nebula, etc.)
            - catalogue: Source catalogue
            - constellation: Constellation
            - notes: User notes

    Returns:
        Created item with ID, or None on error
    """
    astrodex = load_user_astrodex(user_id, username)

    # Check if item already exists (by name)
    item_name = text_or_empty(item_data.get('name'), MAX_NAME_LENGTH).strip()
    if not item_name:
        logger.error("Item name is required")
        return None

    source_catalogue = text_or_empty(item_data.get('catalogue'))

    # Check for duplicate (same exact name OR same cross-catalogue object)
    if is_item_in_astrodex(user_id, item_name, source_catalogue):
        logger.warning(f"Item {item_name} already exists in astrodex")
        return None

    new_item = _new_item(item_name, source_catalogue, item_data)
    astrodex['items'].append(new_item)

    if save_user_astrodex(user_id, astrodex, username=username):
        return new_item
    return None


def ensure_astrodex_items(
    user_id: str, items_data: Sequence[dict[str, Any]], username: str | None = None
) -> list[str | None]:
    """The id of the Astrodex item of each target, created when there is none yet.

    *items_data* describes the targets as ``create_astrodex_item`` takes them. The Astrodex is
    read and written once, however many there are. A target without a name, or whose item could
    not be saved, gets None.
    """
    astrodex = load_user_astrodex(user_id, username)
    index = _ItemIndex(astrodex['items'])
    items: list[dict[str, Any] | None] = []
    created: set[str] = set()
    for item_data in items_data:
        name = text_or_empty(item_data.get('name'), MAX_NAME_LENGTH).strip()
        catalogue = text_or_empty(item_data.get('catalogue'))
        item = index.find(name, catalogue) if name else None
        if name and item is None:
            item = _new_item(name, catalogue, item_data)
            astrodex['items'].append(item)
            index.add(item)
            created.add(item['id'])
        items.append(item)
    if created and not save_user_astrodex(user_id, astrodex, username=username):
        items = [None if item is None or item['id'] in created else item for item in items]
    return [str(item['id']) if item and item.get('id') else None for item in items]


def _new_item(item_name: str, source_catalogue: str, item_data: dict[str, Any]) -> dict[str, Any]:
    """The record of a new item, not stored yet."""
    # No location on the item itself (v1.2 originally stamped one here, but
    # that implies a single object was only ever observed from one place -
    # false in practice, since the same object gets re-photographed across
    # sessions/sites over an item's lifetime). Location lives on each picture
    # instead; the UI derives an "observed at" summary from the item's
    # pictures rather than storing a redundant, potentially-stale item field.
    new_item = {
        'id': str(uuid.uuid4()),
        'name': item_name,
        'type': text_or_empty(item_data.get('type', 'Unknown')),
        'catalogue': source_catalogue,
        'constellation': text_or_empty(item_data.get('constellation')),
        'notes': text_or_empty(item_data.get('notes')),
        'pictures': [],
        'created_at': datetime.now(UTC).isoformat(),
        'updated_at': datetime.now(UTC).isoformat(),
    }
    _shorten_texts(new_item, _ITEM_TEXT_LIMITS)

    external_aliases = _sanitize_external_aliases(item_data.get('external_aliases'))
    if external_aliases:
        new_item['external_aliases'] = external_aliases
    return new_item


def get_astrodex_item(user_id: str, item_id: str) -> dict[str, Any] | None:
    """Get a specific item from user's astrodex"""
    astrodex = load_user_astrodex(user_id)

    for item in astrodex['items']:
        if item['id'] == item_id:
            return item

    return None


def count_pictures_for_location(location_id: str) -> int:
    """Count Astrodex pictures (all users) referencing a location preset.

    Location lives on pictures, not items (v1.2) - an item itself is never
    tied to one place. Read-only pre-delete check: deleting a preset never
    cascades to Astrodex - pictures keep their frozen location_name snapshot.
    """
    if not location_id:
        return 0
    return queries.count_astrodex_pictures(location_id=location_id)


def count_pictures_for_combination(combination_id: str, user_id: str | None = None) -> int:
    """Count Astrodex pictures (of one user, or of all) referencing an equipment combination.

    Delete-guard pre-check for equipment_profiles.delete_combination(). Mirrors
    count_pictures_for_location(): counts every user's pictures (not
    get_visible_astrodex()'s privacy-aware merge) since a delete-guard must catch
    every reference regardless of what the deleting user can currently see.
    """
    if not combination_id:
        return 0
    return queries.count_astrodex_pictures(combination_id=combination_id, user_id=user_id)


def build_combination_photo_index(
    current_user_id: str,
    current_username: str | None = None,
    private_mode: bool = False,
    usernames_by_id: dict[str, str] | None = None,
) -> dict[str, list[dict[str, Any]]]:
    """Index every visible Astrodex picture by its combination_id (pictures with none are
    skipped). Reuses get_visible_astrodex()'s privacy rules (own-only vs merged-across-users),
    so combination photo stats never expose more than the rest of Astrodex already does.

    Call once per request and look up per combination via summarize_combination_pictures() -
    computing this fresh for every combination in a list would re-scan all Astrodex data
    once per combination.
    """
    visible = get_visible_astrodex(current_user_id, current_username, private_mode, usernames_by_id)
    index: dict[str, list[dict[str, Any]]] = {}
    for item in visible.get('items', []):
        for picture in item.get('pictures', []):
            combination_id = picture.get('combination_id')
            if not combination_id:
                continue
            annotated = dict(picture)
            annotated['item_id'] = item.get('id')
            annotated['item_name'] = item.get('name')
            index.setdefault(combination_id, []).append(annotated)
    return index


def get_pictures_for_combination(
    combination_id: str,
    current_user_id: str,
    current_username: str | None = None,
    private_mode: bool = False,
    usernames_by_id: dict[str, str] | None = None,
) -> list[dict[str, Any]]:
    """Like build_combination_photo_index() but for a single combination_id - use this for the
    single-combination endpoint instead of indexing every other combination's pictures too."""
    visible = get_visible_astrodex(current_user_id, current_username, private_mode, usernames_by_id)
    pictures: list[dict[str, Any]] = []
    for item in visible.get('items', []):
        for picture in item.get('pictures', []):
            if picture.get('combination_id') != combination_id:
                continue
            annotated = dict(picture)
            annotated['item_id'] = item.get('id')
            annotated['item_name'] = item.get('name')
            pictures.append(annotated)
    return pictures


def summarize_combination_pictures(pictures: list[dict[str, Any]]) -> dict[str, Any]:
    """Compute {photo_count, average_rating, picture_refs} for one combination's pictures.

    average_rating is the mean of only the *rated* pictures (unrated ones count toward
    photo_count but are excluded from the average, not treated as a zero).

    A rating that isn't a number counts as unrated as well. Ratings are validated on write,
    so a non-numeric one means hand-edited or legacy data on disk - and a single such entry
    must not raise and take down every endpoint that reports combination stats. It is logged
    rather than dropped silently, since nothing else would reveal the bad record.
    """
    ratings = []
    for picture in pictures:
        value = picture.get('rating')
        if value is None:
            continue
        rating = finite_number(value)
        if rating is None:
            logger.warning(
                "Ignoring non-numeric rating %r on picture %s - counting it as unrated",
                value,
                picture.get('id'),
            )
            continue
        ratings.append(rating)
    return {
        'photo_count': len(pictures),
        'average_rating': round(sum(ratings) / len(ratings), 2) if ratings else None,
        'picture_refs': pictures,
    }


def update_astrodex_item(user_id: str, item_id: str, updates: dict[str, Any]) -> dict[str, Any] | None:
    """Update an existing item in user's astrodex"""
    astrodex = load_user_astrodex(user_id)

    for item in astrodex['items']:
        if item['id'] == item_id:
            # Update allowed fields
            allowed_fields = ['type', 'constellation', 'notes']
            for field in allowed_fields:
                if field in updates:
                    item[field] = text_or_empty(updates[field], _ITEM_TEXT_LIMITS[field])

            item['updated_at'] = datetime.now(UTC).isoformat()

            if save_user_astrodex(user_id, astrodex):
                return item
            return None

    return None


def owns_picture_file(user_id: str, filename: Any) -> bool:
    """Whether the picture file a record of ``user_id`` names belongs to that account.

    All accounts share one images directory, so a record alone does not prove whose file it
    names: every read or deletion of a file through a record checks this first. An uploaded
    file carries the id of its account. An older name without an account id belongs to the
    account that records it, unless another account records it too: it is then left alone.
    """
    if not user_id or not isinstance(filename, str) or not filename or '/' in filename or '\\' in filename:
        return False
    if filename.startswith(f'{user_id}_'):
        return True
    if file_account_id(filename):
        return False
    return not queries.astrodex_picture_used_by_others(filename, user_id)


def picture_file_path(user_id: str, filename: Any) -> str | None:
    """Absolute path of a picture file of ``user_id``, or None when it is not theirs.

    The only way from a picture record to its file. The file itself may be missing.
    """
    return _resolve_image_file_path(filename) if owns_picture_file(user_id, filename) else None


def is_own_upload(user_id: str | None, filename: Any) -> bool:
    """Whether ``filename`` is a picture ``user_id`` sent through the upload route.

    The check for a file name received from a client: exactly the name the server gave to
    the upload, and a file that exists.
    """
    if not user_id or not isinstance(filename, str) or not filename.startswith(user_id):
        return False
    if not _UPLOAD_SUFFIX.fullmatch(filename[len(user_id) :]):
        return False
    file_path = _resolve_image_file_path(filename)
    return file_path is not None and os.path.isfile(file_path)


def _resolve_image_file_path(filename: str | None) -> str | None:
    """Resolve a stored picture filename to an absolute path inside ASTRODEX_IMAGES_DIR,
    or None if it escapes that directory.

    Containment only: use picture_file_path(), which also checks whose file it is.
    """
    if not filename:
        return None
    base_dir = os.path.realpath(ASTRODEX_IMAGES_DIR)
    file_path = os.path.realpath(os.path.join(base_dir, filename))
    if not file_path.startswith(base_dir + os.sep):
        return None
    return file_path


def delete_astrodex_item(user_id: str, item_id: str) -> bool:
    """Delete an astrodex item"""
    astrodex = load_user_astrodex(user_id)

    # Find the item to delete and get all picture filenames
    item_to_delete = None
    for item in astrodex['items']:
        if item['id'] == item_id:
            item_to_delete = item
            break

    # Delete all associated image files
    if item_to_delete and 'pictures' in item_to_delete:
        for picture in item_to_delete['pictures']:
            filename = picture.get('filename')
            file_path = picture_file_path(user_id, filename)
            if file_path:
                try:
                    if os.path.exists(file_path):
                        os.remove(file_path)
                        logger.info(f"Deleted image file: {file_path}")
                except OSError as e:
                    logger.error(f"Error deleting image file {filename}: {e}")
                    # Continue anyway - the metadata will still be removed

    # Remove the item from the list
    original_count = len(astrodex['items'])
    astrodex['items'] = [item for item in astrodex['items'] if item['id'] != item_id]

    if len(astrodex['items']) < original_count:
        return save_user_astrodex(user_id, astrodex)

    return False


def add_picture_to_item(user_id: str, item_id: str, picture_data: dict[str, Any]) -> dict[str, Any] | None:
    """
    Add a picture to an astrodex item

    Args:
        user_id: User's UUID
        item_id: Item ID
        picture_data: Dictionary containing:
            - filename: Image filename. Refused when the file belongs to another
              account (owns_picture_file); a name sent by a client is checked more
              strictly before, with is_own_upload().
            - date: Observation date
            - exposition_time: Sub-exposure length in whole seconds, or None (v1.3+;
              validated server-side in blueprints/astrodex.py - a pre-v1.3 picture may
              still carry a free-text legacy value, shown as-is but never reinterpreted)
            - frames: Number of sub-exposures, or None (validated server-side)
            - integration_minutes: Total integration time in minutes, or None - the third
              leg of the frames/exposition_time/integration_minutes triangle, auto-computed
              client-side from whichever two of the three are known
            - device: Device/telescope used
            - filters: Filters used
            - notes: Picture notes
            - location_id / location_name / latitude / longitude / elevation:
              where this picture was taken (v1.2, resolved server-side from
              the uploader's chosen location - see new_item's location fields
              for the same best-effort-id/frozen-name split). Coordinates and
              notes are private to the picture's owner: get_visible_astrodex()
              shows other users the fields of _SHARED_PICTURE_FIELDS only.
            - combination_id: linked equipment combination (validated server-side
              in blueprints/astrodex.py before this is called), or None for the
              free-text "Other equipment" path.
            - combination_used_components: frozen snapshot of which parts of the
              combination were actually used for this photo (e.g.
              {"telescope": true, "camera": true, "filter_ids": [...]})  - purely
              informational, never recomputed even if the combination is edited
              later.
            - rating: 0.0-5.0 in 0.5 steps, or None if not yet rated (validated
              server-side).
            - enhanced_by / enhanced_at / enhanced_from_picture_id /
              enhanced_parameters / enhanced_source_version: provenance stamps
              for a picture produced by re-processing an existing one through
              MyAstroShine (observation/myastroshine_integration.py). Only added
              to the stored picture when present. Immutable once set - they are
              deliberately absent from update_picture()'s allowed_fields.

    Returns:
        Created picture with ID, or None on error
    """
    filename = picture_data.get('filename') or ''
    if filename and not owns_picture_file(user_id, filename):
        logger.warning(f"Refused a picture of user {user_id}: its file belongs to another account")
        return None

    astrodex = load_user_astrodex(user_id)

    for item in astrodex['items']:
        if item['id'] == item_id:
            # Create new picture entry
            # A single item can be re-imaged across multiple sessions/sites over
            # its lifetime, so each picture gets its own location snapshot rather
            # than inheriting the item's (first-logged) location.
            new_picture = {
                'id': str(uuid.uuid4()),
                'filename': filename,
                'date': picture_data.get('date', ''),
                'exposition_time': picture_data.get('exposition_time'),
                'device': picture_data.get('device', ''),
                'filters': picture_data.get('filters', ''),
                'iso': picture_data.get('iso', ''),
                'frames': picture_data.get('frames'),
                'integration_minutes': picture_data.get('integration_minutes'),
                'notes': picture_data.get('notes', ''),
                'location_id': picture_data.get('location_id') or None,
                'location_name': picture_data.get('location_name') or None,
                'latitude': picture_data.get('latitude'),
                'longitude': picture_data.get('longitude'),
                'elevation': picture_data.get('elevation'),
                'combination_id': picture_data.get('combination_id') or None,
                'combination_used_components': clean_used_components(picture_data.get('combination_used_components'))
                or None,
                'rating': picture_data.get('rating'),
                'is_main': False,  # New pictures are not main by default
                'created_at': datetime.now(UTC).isoformat(),
            }

            # MyAstroShine re-processing provenance - only stored when supplied,
            # and immutable afterwards (not in update_picture's allowed_fields).
            for enhanced_field in (
                'enhanced_by',
                'enhanced_at',
                'enhanced_from_picture_id',
                'enhanced_parameters',
                'enhanced_source_version',
            ):
                if picture_data.get(enhanced_field) is not None:
                    new_picture[enhanced_field] = picture_data[enhanced_field]
            _clean_picture(new_picture)
            _shorten_texts(new_picture, _PICTURE_TEXT_LIMITS)

            # If this is the first picture, make it main
            if not item['pictures']:
                new_picture['is_main'] = True

            item['pictures'].append(new_picture)
            item['updated_at'] = datetime.now(UTC).isoformat()

            if save_user_astrodex(user_id, astrodex):
                return new_picture
            return None

    return None


def update_picture(user_id: str, item_id: str, picture_id: str, updates: dict[str, Any]) -> dict[str, Any] | None:
    """Update a picture in an astrodex item"""
    astrodex = load_user_astrodex(user_id)

    for item in astrodex['items']:
        if item['id'] == item_id:
            for picture in item['pictures']:
                if picture['id'] == picture_id:
                    # Update allowed fields. Unlike Astrodex items (location
                    # frozen at creation), a picture's location is correctable
                    # after the fact - pictures are often uploaded well after
                    # the session (stacking/processing takes time), so the
                    # auto-captured active-location-at-upload-time can be wrong,
                    # and old pictures predating this field have none at all.
                    allowed_fields = [
                        'date',
                        'exposition_time',
                        'device',
                        'filters',
                        'iso',
                        'frames',
                        'integration_minutes',
                        'notes',
                        'location_id',
                        'location_name',
                        'latitude',
                        'longitude',
                        'elevation',
                        'combination_id',
                        'combination_used_components',
                        'rating',
                    ]
                    for field in allowed_fields:
                        if field in updates:
                            picture[field] = updates[field]
                    if 'combination_used_components' in updates:
                        picture['combination_used_components'] = clean_used_components(
                            updates['combination_used_components']
                        )
                    _clean_picture(picture)

                    item['updated_at'] = datetime.now(UTC).isoformat()

                    if save_user_astrodex(user_id, astrodex):
                        return picture
                    return None

    return None


def delete_picture(user_id: str, item_id: str, picture_id: str) -> bool:
    """Delete a picture from an astrodex item"""
    astrodex = load_user_astrodex(user_id)

    for item in astrodex['items']:
        if item['id'] == item_id:
            original_count = len(item['pictures'])
            was_main = False
            deleted_filename = None

            # Check if deleted picture was main and get filename
            for pic in item['pictures']:
                if pic['id'] == picture_id:
                    if pic.get('is_main', False):
                        was_main = True
                    deleted_filename = pic.get('filename')
                    break

            # Remove the picture from the list
            item['pictures'] = [pic for pic in item['pictures'] if pic['id'] != picture_id]

            # If we deleted the main picture and there are other pictures, make the first one main
            if was_main and item['pictures']:
                item['pictures'][0]['is_main'] = True

            if len(item['pictures']) < original_count:
                item['updated_at'] = datetime.now(UTC).isoformat()

                # Delete the physical file if it exists
                if deleted_filename:
                    file_path = picture_file_path(user_id, deleted_filename)
                    if file_path:
                        try:
                            if os.path.exists(file_path):
                                os.remove(file_path)
                                logger.info(f"Deleted image file: {file_path}")
                        except OSError as e:
                            logger.error(f"Error deleting image file {deleted_filename}: {e}")
                            # Continue anyway - the metadata is still removed

                return save_user_astrodex(user_id, astrodex)

    return False


def set_main_picture(user_id: str, item_id: str, picture_id: str) -> bool:
    """Set a picture as the main picture for an item"""
    astrodex = load_user_astrodex(user_id)

    for item in astrodex['items']:
        if item['id'] == item_id:
            # First, unset all pictures as main
            for picture in item['pictures']:
                picture['is_main'] = False

            # Then set the specified picture as main
            for picture in item['pictures']:
                if picture['id'] == picture_id:
                    picture['is_main'] = True
                    item['updated_at'] = datetime.now(UTC).isoformat()
                    return save_user_astrodex(user_id, astrodex)

    return False


def set_picture_public(user_id: str, item_id: str, picture_id: str, public: bool) -> dict[str, Any] | None:
    """Show a picture on the owner's public page, or withdraw it. The only place that does either.

    Returns the picture, None when there is none to show (unknown, or without a file of this account).
    """
    astrodex = load_user_astrodex(user_id)
    for item in astrodex['items']:
        if item['id'] != item_id:
            continue
        for picture in item['pictures']:
            if picture['id'] != picture_id:
                continue
            if public == (PUBLIC_ID_FIELD in picture):
                return picture
            if public:
                if picture_file_path(user_id, picture.get('filename')) is None:
                    return None
                picture[PUBLIC_ID_FIELD] = secrets.token_hex(8)
            else:
                del picture[PUBLIC_ID_FIELD]
            return picture if save_user_astrodex(user_id, astrodex) else None
    return None


def get_main_picture(item: dict[str, Any]) -> dict[str, Any] | None:
    """Get the main picture for an item, or None if no pictures"""
    if not item.get('pictures'):
        return None

    # Find main picture
    for picture in item['pictures']:
        if picture.get('is_main', False):
            return picture

    # If no main picture is set, return first picture
    return item['pictures'][0] if item['pictures'] else None


def _requested_identity(item_name: str, catalogue: str) -> tuple[set[str], set[str], set[str]]:
    """What a target can be recognized by: its normalized names, SkyTonight group ids and alias names."""
    candidates = _extract_name_candidates(item_name)
    names = {_normalize_name(candidate) for candidate in candidates if _normalize_name(candidate)}
    group_ids: set[str] = set()
    alias_names: set[str] = set()
    for candidate in candidates or [item_name]:
        group_id, aliases = _get_alias_metadata(catalogue, candidate)
        if group_id:
            group_ids.add(group_id)
        alias_names.update(_normalize_name(value) for value in aliases.values() if value)
    alias_names.discard('')
    return names, group_ids, alias_names


class _ItemIndex:
    """Astrodex items by everything ``_find_matching_astrodex_item`` compares.

    To look many targets up: each one is then compared with the few items that share a name or a
    group with it, not with the whole Astrodex.
    """

    def __init__(self, items: Sequence[dict[str, Any]]) -> None:
        self._items: list[dict[str, Any]] = []
        self._positions: dict[tuple[str, str], list[int]] = {}
        for item in items:
            self.add(item)

    def add(self, item: dict[str, Any]) -> None:
        group_id, aliases = _get_item_alias_metadata(item)
        names = {_normalize_name(value) for value in (item.get('name', ''), *aliases.values()) if value}
        for key in self._keys(names, {group_id}):
            self._positions.setdefault(key, []).append(len(self._items))
        self._items.append(item)

    def find(self, item_name: str, catalogue: str) -> dict[str, Any] | None:
        names, group_ids, alias_names = _requested_identity(item_name, catalogue)
        keys = self._keys(names | alias_names, group_ids)
        positions = {position for key in keys for position in self._positions.get(key, ())}
        return _find_matching_astrodex_item(
            [self._items[position] for position in sorted(positions)], item_name, catalogue
        )

    @staticmethod
    def _keys(names: set[str], group_ids: set[str]) -> set[tuple[str, str]]:
        return {('name', name) for name in names if name} | {('group', group) for group in group_ids if group}


def _find_matching_astrodex_item(
    items: list[dict[str, Any]], item_name: str, catalogue: str = ''
) -> dict[str, Any] | None:
    """Return the first item in *items* that represents the same object as ``item_name``.

    Shared matching core behind ``is_item_in_astrodex*`` / ``find_item_in_astrodex``.
    Checks, most reliable first:

    1. Exact (normalized) name equality.
    2. Same SkyTonight alias-group id - the authoritative "same target" signal.
    3. Cross-catalogue alias-name overlap, but only when the two objects don't already
       resolve to two *different* SkyTonight targets. Some catalogues hand distinct
       objects the same common name (NGC 6992 and NGC 6995 both carry the "Eastern Veil"
       CommonName); a shared alias must not collapse those into a false duplicate.
    """
    requested_normalized_names, requested_group_ids, requested_alias_names = _requested_identity(item_name, catalogue)

    for item in items:
        existing_name_normalized = _normalize_name(item.get('name', ''))
        if existing_name_normalized and existing_name_normalized in requested_normalized_names:
            return item

        existing_group_id, existing_aliases = _get_item_alias_metadata(item)

        if existing_group_id and existing_group_id in requested_group_ids:
            return item

        # Both sides resolve to a SkyTonight target, but to different ones: genuinely
        # different objects, so skip the looser alias-name matching below.
        if requested_group_ids and existing_group_id and existing_group_id not in requested_group_ids:
            continue

        if requested_alias_names:
            existing_alias_names = {_normalize_name(value) for value in existing_aliases.values() if value}
            if existing_alias_names and (requested_alias_names & existing_alias_names):
                return item
            if existing_name_normalized in requested_alias_names:
                return item

        if catalogue and existing_aliases:
            alias_name = _get_alias_for_catalogue(existing_aliases, catalogue)
            if alias_name and _normalize_name(alias_name) in requested_normalized_names:
                return item

    return None


def is_item_in_astrodex_with_catalogue(user_id: str, item_name: str, catalogue: str = '') -> bool:
    """Check if an item exists by exact name or cross-catalogue aliases group."""
    astrodex = load_user_astrodex(user_id)
    return _find_matching_astrodex_item(astrodex['items'], item_name, catalogue) is not None


def is_item_in_astrodex(user_id: str, item_name: str, catalogue: str = '') -> bool:
    """Compatibility wrapper to support optional catalogue context."""
    return is_item_in_astrodex_with_catalogue(user_id, item_name, catalogue)


def find_item_in_astrodex(user_id: str, item_name: str, catalogue: str = '') -> dict[str, Any] | None:
    """Return the matching astrodex item (or None) - same matching rules as is_item_in_astrodex."""
    astrodex = load_user_astrodex(user_id)
    return _find_matching_astrodex_item(astrodex['items'], item_name, catalogue)


def is_item_in_preloaded_astrodex(astrodex_data: dict[str, Any], item_name: str, catalogue: str = '') -> bool:
    """Same logic as is_item_in_astrodex_with_catalogue but uses pre-loaded data.

    Avoids repeated disk reads when checking many items against the same
    astrodex (e.g. annotating 1 000 DSO rows in a single API call).
    """
    items = astrodex_data.get('items', []) if isinstance(astrodex_data, dict) else []
    return _find_matching_astrodex_item(items, item_name, catalogue) is not None


def enrich_item_with_catalogue_aliases(item: dict[str, Any]) -> dict[str, Any]:
    """Attach aliases metadata at runtime (not persisted).

    Prefers the live SkyTonight DSO catalogue lookup; falls back to the item's own
    persisted `external_aliases` (SIMBAD-derived alternate names captured at add-time,
    mainly for stars - see _sanitize_external_aliases) when that lookup finds nothing.
    """
    catalogue_aliases.merge_item_with_alias_entry(item)
    if not item.get('catalogue_aliases'):
        external = item.get('external_aliases')
        if isinstance(external, dict) and external:
            item['catalogue_aliases'] = dict(external)
    return item


def switch_item_catalogue_name(user_id: str, item_id: str, target_catalogue: str) -> dict[str, Any] | None:
    """Switch displayed object name to one of its catalogue aliases."""
    astrodex = load_user_astrodex(user_id)

    for item in astrodex['items']:
        if item['id'] != item_id:
            continue

        enrich_item_with_catalogue_aliases(item)
        aliases = item.get('catalogue_aliases', {})
        if not isinstance(aliases, dict) or not aliases:
            raise ValueError('No catalogue aliases available for this item')

        if target_catalogue not in aliases:
            raise ValueError('Requested catalogue name is not available for this item')

        target_name = aliases[target_catalogue]
        target_group_id, target_aliases = _get_alias_metadata(target_catalogue, target_name)
        if not target_aliases:
            target_aliases = aliases

        # Prevent duplicates on rename/switch
        for existing_item in astrodex['items']:
            if existing_item['id'] == item_id:
                continue

            existing_group_id, _ = _get_item_alias_metadata(existing_item)

            if target_group_id and existing_group_id and target_group_id == existing_group_id:
                raise ValueError('An equivalent object already exists in your Astrodex')

            if _normalize_name(existing_item.get('name', '')) == _normalize_name(target_name):
                raise ValueError('An item with this name already exists in your Astrodex')

        item['name'] = target_name
        item['catalogue'] = target_catalogue
        if target_aliases:
            item['catalogue_aliases'] = target_aliases
        else:  # pragma: no cover - target_aliases falls back to the item's aliases, checked non-empty above
            item.pop('catalogue_aliases', None)
        item.pop('catalogue_group_id', None)
        item['updated_at'] = datetime.now(UTC).isoformat()

        if save_user_astrodex(user_id, astrodex):
            return item
        return None

    return None


def get_astrodex_stats(user_id: str) -> dict[str, Any]:
    """Get statistics about user's astrodex"""
    astrodex = load_user_astrodex(user_id)
    return _build_stats_from_items(astrodex['items'])


def get_constellations_list() -> list[str]:
    """Get the full names of the 88 IAU constellations, in alphabetical order"""
    return list(IAU_CONSTELLATIONS.values())
