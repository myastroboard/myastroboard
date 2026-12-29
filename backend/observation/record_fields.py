"""Field checks shared by the records of this package: Astrodex, Observation Log, wishlist, projects.

The figures of these records are added up over a whole log and, in the Community, over every member;
their names are compared and sorted together. The bounds below are far beyond any real night and keep
each value usable by the pages that combine them.
"""

import math
from typing import Any

from utils.json_values import finite_number, text_or_empty

MAX_FRAMES = 1_000_000
MAX_SUB_EXPOSURE_SECONDS = 86_400
# Almost two years of exposure on one target
MAX_INTEGRATION_MINUTES = 1_000_000

MAX_ALIASES = 40
_ALIAS_CATALOGUE_LENGTH = 80
_ALIAS_NAME_LENGTH = 200

MAX_COMPONENT_IDS = 100
_COMPONENT_FLAGS = ('telescope', 'camera', 'guide_camera', 'mount')
_COMPONENT_ID_LISTS = ('filter_ids', 'accessory_ids')
_ID_LENGTH = 80


def clean_aliases(value: Any) -> dict[str, str]:
    """The other catalogue names of a target (catalogue -> name): short texts, a bounded number of them."""
    if not isinstance(value, dict):
        return {}
    cleaned: dict[str, str] = {}
    for catalogue, name in value.items():
        if len(cleaned) >= MAX_ALIASES:
            break
        catalogue_text = text_or_empty(catalogue, _ALIAS_CATALOGUE_LENGTH).strip()
        name_text = text_or_empty(name, _ALIAS_NAME_LENGTH).strip()
        if catalogue_text and name_text:
            cleaned[catalogue_text] = name_text
    return cleaned


def clean_used_components(value: Any) -> dict[str, Any] | None:
    """Which parts of a combination were used: known on/off fields and lists of ids, or None."""
    if not isinstance(value, dict):
        return None
    cleaned: dict[str, Any] = {name: value[name] for name in _COMPONENT_FLAGS if isinstance(value.get(name), bool)}
    for name in _COMPONENT_ID_LISTS:
        ids = value.get(name)
        if isinstance(ids, list):
            cleaned[name] = [
                item for item in ids[:MAX_COMPONENT_IDS] if isinstance(item, str) and len(item) <= _ID_LENGTH
            ]
    return cleaned


def number_or_label(value: Any, max_length: int = 64) -> float | str | None:
    """A catalogue figure kept as it was displayed: a finite number, or a short text ("21h 31m 48s")."""
    if isinstance(value, str):
        return value.strip()[:max_length] or None
    if isinstance(value, bool) or not isinstance(value, (int, float)) or finite_number(value) is None:
        return None
    return value


def coerce_rating(data: dict[str, Any]) -> str | None:
    """Set ``data['rating']`` to a clean float (0-5 in 0.5 steps) or None; the error message when invalid.

    Refused rather than dropped, unlike free text: it is a value the user explicitly set with the
    star widget.
    """
    value = data.get('rating')
    if value is None or value == '':
        data['rating'] = None
        return None
    try:
        rating = float(value)
    except TypeError, ValueError, OverflowError:
        return 'rating must be a number between 0 and 5'
    if not (0 <= rating <= 5) or (rating * 2) != int(round(rating * 2)):
        return 'rating must be between 0 and 5 in 0.5 steps'
    data['rating'] = rating
    return None


def _coerce_whole_number(data: dict[str, Any], field: str, maximum: int, invalid: str) -> str | None:
    value = data[field]
    if value is None or value == '':
        data[field] = None
        return None
    try:
        number = int(value)
    except TypeError, ValueError, OverflowError:
        return invalid
    if number < 0:
        return invalid
    if number > maximum:
        return f'{field} must be {maximum} at most'
    data[field] = number
    return None


def coerce_picture_capture(data: dict[str, Any]) -> str | None:
    """Check ``exposition_time``, ``frames`` and ``integration_minutes`` of a picture, in place.

    Only the fields present are looked at, so an edit of other fields never disturbs them. They come
    from number inputs, so a bad value is refused (the error message is returned) rather than dropped.
    A free-text exposure from before 1.3 stays as stored: the edit form never sends it back.
    """
    if 'exposition_time' in data:
        error = _coerce_whole_number(
            data, 'exposition_time', MAX_SUB_EXPOSURE_SECONDS, 'exposition_time must be a whole number of seconds'
        )
        if error:
            return error
    if 'frames' in data:
        error = _coerce_whole_number(data, 'frames', MAX_FRAMES, 'frames must be a whole number')
        if error:
            return error
    if 'integration_minutes' in data:
        value = data['integration_minutes']
        if value is None or value == '':
            data['integration_minutes'] = None
            return None
        try:
            minutes = float(value)
        except TypeError, ValueError, OverflowError:
            return 'integration_minutes must be a number'
        if not math.isfinite(minutes) or minutes < 0:
            return 'integration_minutes must be a number'
        if minutes > MAX_INTEGRATION_MINUTES:
            return f'integration_minutes must be {MAX_INTEGRATION_MINUTES} at most'
        data['integration_minutes'] = minutes
    return None
