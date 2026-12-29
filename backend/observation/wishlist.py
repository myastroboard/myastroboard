"""Wishlist storage and business logic (v1.5).

A wishlist item records **intent**: an object the user wants to capture. It is the only
new persistent state Session Analytics introduces; everything else in v1.5 is derived.

Two deliberate design rules
---------------------------
1. **"Captured" is never stored.** Whether a wishlist object has been captured is
   recomputed on every read from the Observation Log and the Astrodex (see
   :func:`annotate_captured`). A stored boolean would go stale the moment an entry is
   edited or a session deleted, and silently-wrong progress is worse than none.
2. **Coordinates are resolved and frozen at add time.** ``ra_deg``/``dec_deg`` come from
   :func:`observation.target_coordinates.resolve_target`, so the visibility pass is a
   pure numeric loop and never has to re-parse the heterogeneous ``ra`` field that Plan
   My Night and the Observation Log carry (see that module's docstring).

Storage mirrors ``observation_sessions``: one document per user in the database
(``user_documents``, kind ``wishlist``), validated before every write. Wishlists are
permanently private, like the Observation Log - there is no shared or merged view.
"""

import uuid
from collections.abc import Iterable, Sequence
from datetime import UTC, datetime
from typing import Any

from db import documents
from observation import target_coordinates
from observation.record_fields import clean_aliases
from utils import normalize_catalogue_key as _normalize_key
from utils.constants import MAX_WISHLIST_ITEMS
from utils.logging_config import get_logger

logger = get_logger(__name__)

# user_documents kind of the per-user wishlist
WISHLIST_KIND = 'wishlist'

PRIORITIES = ('high', 'normal', 'low')
DEFAULT_PRIORITY = 'normal'

# Where an item came from - display-only, but it tells the user why something is on the
# list months later, and lets the beginner-catalog seeding be recognised.
SOURCES = ('skytonight', 'catalogue_collection', 'beginner_catalog', 'astrodex', 'manual')
DEFAULT_SOURCE = 'manual'

# Fields a PATCH may change. Everything else - the frozen target identity, the resolved
# coordinates, the ids and timestamps - is set once at add time.
UPDATABLE_FIELDS = ('priority', 'notes')

_MAX_NOTES_LENGTH = 2000

# Categories whose objects move measurably between sessions, so a frozen RA/Dec would be
# wrong within weeks. They are still legitimate wishes ("photograph Jupiter"), they just
# never get a fixed-coordinate visibility window - the same distinction
# ``observation/visibility_calendar.py`` draws with its own _UNSUPPORTED_CATEGORIES.
MOVING_CATEGORIES = ('bodies', 'comets')
_MOVING_TYPE_TOKENS = ('planet', 'comet', 'asteroid', 'moon', 'minor')


def is_moving_target(category: Any, object_type: Any) -> bool:
    """Whether a resolved target's position changes over the horizon of a wishlist."""
    if str(category or '').strip().lower() in MOVING_CATEGORIES:
        return True
    lowered = str(object_type or '').strip().lower()
    return any(token in lowered for token in _MOVING_TYPE_TOKENS)


def _now_iso() -> str:
    return datetime.now(UTC).isoformat()


def _clean_text(value: Any, max_length: int = _MAX_NOTES_LENGTH) -> str:
    return str(value or '').strip()[:max_length]


def _optional_text(value: Any, max_length: int = 200) -> str | None:
    cleaned = _clean_text(value, max_length)
    return cleaned or None


def _default_payload(user_id: str, username: str | None = None) -> dict[str, Any]:
    now = _now_iso()
    return {
        'user_id': user_id,
        'username': username or 'unknown',
        'items': [],
        'created_at': now,
        'updated_at': now,
    }


def load_user_wishlist(user_id: str, username: str | None = None) -> dict[str, Any]:
    """Load a user's wishlist.

    Never raises: an unreadable or malformed stored value yields an empty payload,
    mirroring ``observation_sessions.load_user_sessions``.
    """
    try:
        data = documents.get_document(user_id, WISHLIST_KIND)
    except Exception as error:
        logger.error(f'Error loading wishlist for user {user_id}: {error}')
        return _default_payload(user_id, username)

    if not isinstance(data, dict):
        if data is not None:
            logger.error(f'Stored wishlist of user {user_id} is malformed; starting from empty')
        return _default_payload(user_id, username)

    data.setdefault('user_id', user_id)
    data.setdefault('created_at', _now_iso())
    data.setdefault('updated_at', _now_iso())
    if not isinstance(data.get('items'), list):
        data['items'] = []
    data['items'] = [item for item in data['items'] if isinstance(item, dict)]
    for item in data['items']:
        if 'catalogue_aliases' in item:
            item['catalogue_aliases'] = clean_aliases(item['catalogue_aliases'])
    data.setdefault('username', username or 'unknown')
    return data


def validate_wishlist_data(data: Any) -> tuple[bool, str]:
    """Validate a well-formed wishlist payload before it is stored."""
    if not isinstance(data, dict):
        return False, 'JSON root is not a dictionary'
    if 'username' not in data:
        return False, "Missing 'username' field"
    if not isinstance(data.get('items'), list):
        return False, "Missing or invalid 'items' field"

    for index, item in enumerate(data['items']):
        if not isinstance(item, dict):
            return False, f'Item {index} must be an object'
        if not item.get('id'):
            return False, f"Item {index} missing 'id' field"
        if not item.get('name'):
            return False, f"Item {index} missing 'name' field"
        if item.get('priority') not in PRIORITIES:
            return False, f'Item {index} has an invalid priority'

    return True, ''


def save_user_wishlist(user_id: str, wishlist_data: dict[str, Any], username: str | None = None) -> bool:
    """Validate and store a user's wishlist (one transaction, nothing half-written)."""
    try:
        wishlist_data['updated_at'] = _now_iso()
        wishlist_data['user_id'] = user_id
        if username:
            wishlist_data['username'] = username
        wishlist_data.setdefault('username', username or 'unknown')
        wishlist_data.setdefault('created_at', _now_iso())

        is_valid, error_message = validate_wishlist_data(wishlist_data)
        if not is_valid:
            raise ValueError(f'JSON validation failed: {error_message}')

        documents.put_document(user_id, WISHLIST_KIND, wishlist_data)
        return True

    except Exception as error:
        logger.error(f'Error saving wishlist for user {user_id}: {error}')
        return False


# ---------------------------------------------------------------------------
# Identity and deduplication
# ---------------------------------------------------------------------------


def item_key(item: dict[str, Any]) -> str:
    """Cross-catalogue identity of a wishlist item.

    The dataset's ``catalogue_group_id`` when the object resolved, so "M 31" and
    "NGC 224" are one wish, else the normalized name.
    """
    return _clean_text(item.get('catalogue_group_id'), 120) or _normalize_key(item.get('name'))


def target_keys(name: Any, group_id: Any, aliases: Any) -> set[Any]:
    """Every normalized identifier a target is known by, for duplicate detection."""
    keys = {_normalize_key(name)}
    group = _clean_text(group_id, 120)
    if group:
        keys.add(group)
    if isinstance(aliases, dict):
        keys.update(_normalize_key(value) for value in aliases.values())
    return {key for key in keys if key}


def _existing_keys(items: Sequence[dict[str, Any]]) -> set[Any]:
    keys = set()
    for item in items:
        keys.update(target_keys(item.get('name'), item.get('catalogue_group_id'), item.get('catalogue_aliases')))
    return keys


def build_wishlist_index(items: Sequence[dict[str, Any]]) -> set[Any]:
    """Every identifier the user's wishlist covers, as one flat set.

    Built once per request so annotating a large SkyTonight result set stays a set
    lookup per row rather than a rescan of the wishlist - the same contract
    ``catalogue_collection.build_astrodex_index`` provides for Astrodex.
    """
    return _existing_keys([item for item in items if isinstance(item, dict)])


def is_target_in_index(
    index: set[Any],
    name: Any,
    catalogue_group_id: Any = '',
    aliases: Any = None,
) -> bool:
    """Whether a SkyTonight/catalogue row is already on the wishlist behind *index*."""
    if not index:
        return False
    return bool(target_keys(name, catalogue_group_id, aliases) & index)


# ---------------------------------------------------------------------------
# Item construction
# ---------------------------------------------------------------------------


def _build_item(target: dict[str, Any]) -> dict[str, Any] | None:
    """Build one wishlist item from a client target payload, or None when unusable."""
    name = _clean_text(target.get('name'), 200)
    if not name:
        return None

    catalogue = _clean_text(target.get('catalogue'), 80)
    identity = target_coordinates.resolve_target(name, catalogue, target.get('ra'), target.get('dec'))

    priority = str(target.get('priority') or DEFAULT_PRIORITY).strip().lower()
    if priority not in PRIORITIES:
        priority = DEFAULT_PRIORITY

    source = str(target.get('source') or DEFAULT_SOURCE).strip().lower()
    if source not in SOURCES:
        source = DEFAULT_SOURCE

    now = _now_iso()

    # A moving target keeps its wish but never a frozen position: storing one would make
    # the visibility pass report a window the object has already left.
    moving = is_moving_target(identity['category'], target.get('type') or identity['object_type'])
    ra_deg = None if moving else identity['ra_deg']
    dec_deg = None if moving else identity['dec_deg']

    return {
        'id': str(uuid.uuid4()),
        'name': name,
        'catalogue': catalogue,
        'type': _clean_text(target.get('type') or identity['object_type'], 80),
        'constellation': _clean_text(target.get('constellation') or identity['constellation'], 80),
        'catalogue_group_id': _clean_text(target.get('catalogue_group_id') or identity['group_id'], 120),
        'catalogue_aliases': clean_aliases(target.get('catalogue_aliases')),
        'target_id': _optional_text(identity['target_id'], 120),
        'ra_deg': ra_deg,
        'dec_deg': dec_deg,
        'resolved': bool(identity['resolved']),
        'placed': ra_deg is not None and dec_deg is not None,
        'moving': moving,
        'priority': priority,
        'notes': _clean_text(target.get('notes')),
        'source': source,
        'created_at': now,
        'updated_at': now,
    }


def add_targets(
    user_id: str,
    username: str,
    targets: Iterable[dict[str, Any]],
) -> dict[str, Any]:
    """Add one or more targets, skipping duplicates and respecting the per-user cap.

    Always list-shaped, even for the single "add to wishlist" button, so there is one
    code path (see feature.md, section 5).

    Returns a report: ``added`` items, plus ``skipped_duplicates``, ``skipped_invalid``
    and ``skipped_full`` counts so the UI can say precisely what happened.
    """
    data = load_user_wishlist(user_id, username)
    items: list[dict[str, Any]] = data['items']
    keys = _existing_keys(items)

    added: list[dict[str, Any]] = []
    skipped_duplicates = 0
    skipped_invalid = 0
    skipped_full = 0

    for target in targets:
        if not isinstance(target, dict):
            skipped_invalid += 1
            continue
        item = _build_item(target)
        if item is None:
            skipped_invalid += 1
            continue

        item_keys = target_keys(item.get('name'), item.get('catalogue_group_id'), item.get('catalogue_aliases'))
        if item_keys & keys:
            skipped_duplicates += 1
            continue
        if len(items) >= MAX_WISHLIST_ITEMS:
            skipped_full += 1
            continue

        items.append(item)
        keys |= item_keys
        added.append(item)

    if added and not save_user_wishlist(user_id, data, username=username):
        return {
            'added': [],
            'skipped_duplicates': skipped_duplicates,
            'skipped_invalid': skipped_invalid,
            'skipped_full': skipped_full,
            'saved': False,
        }

    return {
        'added': added,
        'skipped_duplicates': skipped_duplicates,
        'skipped_invalid': skipped_invalid,
        'skipped_full': skipped_full,
        'saved': True,
    }


def update_item(user_id: str, item_id: str, updates: dict[str, Any]) -> dict[str, Any] | None:
    """Update an item's priority and/or notes. Returns the updated item, or None."""
    data = load_user_wishlist(user_id)

    for item in data['items']:
        if item.get('id') != item_id:
            continue

        for field in UPDATABLE_FIELDS:
            if field not in updates:
                continue
            if field == 'priority':
                priority = str(updates[field] or '').strip().lower()
                if priority not in PRIORITIES:
                    logger.warning(f'Rejected invalid wishlist priority: {updates[field]!r}')
                    return None
                item['priority'] = priority
            else:
                item['notes'] = _clean_text(updates[field])

        item['updated_at'] = _now_iso()
        return item if save_user_wishlist(user_id, data) else None

    return None


def delete_item(user_id: str, item_id: str) -> bool:
    """Remove one item. Returns False when it does not exist or the save fails."""
    data = load_user_wishlist(user_id)
    remaining = [item for item in data['items'] if item.get('id') != item_id]
    if len(remaining) == len(data['items']):
        return False
    data['items'] = remaining
    return save_user_wishlist(user_id, data)


def remove_items(user_id: str, item_ids: Iterable[str]) -> int:
    """Remove every item whose id is in *item_ids*. Returns how many were removed."""
    targets = {str(item_id) for item_id in item_ids if item_id}
    if not targets:
        return 0

    data = load_user_wishlist(user_id)
    remaining = [item for item in data['items'] if item.get('id') not in targets]
    removed = len(data['items']) - len(remaining)
    if not removed:
        return 0

    data['items'] = remaining
    return removed if save_user_wishlist(user_id, data) else 0


# ---------------------------------------------------------------------------
# Derived "captured" state
# ---------------------------------------------------------------------------


def build_captured_index(
    captured_keys: Iterable[str],
    captured_names: Iterable[str] = (),
) -> set[Any]:
    """Normalize the identifiers of everything the user has already captured.

    The caller supplies them: the blueprint layer derives the keys from the Observation
    Log entries and the Astrodex items, because this module must not depend on either.
    """
    index = {str(key).strip() for key in captured_keys if str(key or '').strip()}
    index |= {_normalize_key(name) for name in captured_names if _normalize_key(name)}
    return index


def annotate_captured(items: Sequence[dict[str, Any]], captured_index: set[Any]) -> list[dict[str, Any]]:
    """Return copies of *items* carrying a freshly-derived ``captured`` flag.

    Never persisted - recomputed on every read, so editing an entry or deleting a session
    is reflected immediately instead of leaving a stale boolean on disk.
    """
    annotated: list[dict[str, Any]] = []
    for item in items:
        keys = target_keys(item.get('name'), item.get('catalogue_group_id'), item.get('catalogue_aliases'))
        copied = dict(item)
        copied['captured'] = bool(keys & captured_index)
        annotated.append(copied)
    return annotated


def progress(annotated_items: Sequence[dict[str, Any]]) -> dict[str, int]:
    """The "X of Y captured" counters for the progress bar."""
    captured = sum(1 for item in annotated_items if item.get('captured'))
    return {'captured': captured, 'total': len(annotated_items)}


_PRIORITY_ORDER = {'high': 0, 'normal': 1, 'low': 2}


def sort_items(annotated_items: list[dict[str, Any]], sort: str = 'visibility') -> list[dict[str, Any]]:
    """Order the list for display.

    ``visibility`` (the default) puts what is observable soonest first, still-wanted
    before already-captured; ``priority`` and ``name`` are the manual alternatives.
    Items with no computed visibility sort last within their group rather than first,
    since "unknown" is not "now".
    """

    def visibility_key(item: dict[str, Any]):
        hours = item.get('observable_hours_next')
        rank = -float(hours) if isinstance(hours, (int, float)) else 1.0
        return (bool(item.get('captured')), rank, str(item.get('name') or '').lower())

    def priority_key(item: dict[str, Any]):
        return (
            bool(item.get('captured')),
            _PRIORITY_ORDER.get(str(item.get('priority') or ''), 1),
            str(item.get('name') or '').lower(),
        )

    def name_key(item: dict[str, Any]):
        return (str(item.get('name') or '').lower(),)

    keys = {'visibility': visibility_key, 'priority': priority_key, 'name': name_key}
    return sorted(annotated_items, key=keys.get(sort, visibility_key))
