"""Where the new supernovae and novae are tonight, seen from one place.

The list itself is the same everywhere (:mod:`skytonight.transients`). Here each object gets what
one place makes of it: how high it climbs during the night, when, for how long it is observable
within the limits SkyTonight uses for its own targets, and how far the Moon is.

There is no AstroScore: it needs the brightness of tonight, and only the one of the discovery is known.
"""

import json
from datetime import UTC, date, datetime
from typing import Any

import numpy as np

from skytonight import transients
from skytonight.night_targets import altaz_matrix, current_night_date, moon_separations, night_of, observable_samples
from skytonight.skytonight_calculator import _MIN_OBSERVABLE_HOURS_DSO, _MoonInfo, observing_settings
from utils.logging_config import get_logger
from utils.lru_cache import LruCache
from utils.repo_config import load_config

logger = get_logger(__name__)

# One entry per (place, night, list): a handful of places, and the night before after an update
_cache = LruCache(24)

_NOT_VISIBLE: dict[str, Any] = {
    'observable': False,
    'hours': 0.0,
    'max_altitude': None,
    'best_time': None,
    'moon_distance': None,
}


def clear_cache() -> None:
    """Drop every stored night (tests)."""
    _cache.clear()


def _visibility(
    objects: list[dict[str, Any]], location: dict[str, Any], night_date: date, config: dict[str, Any]
) -> dict[str, Any]:
    """``{'night_start', 'night_end', 'objects': {id: visibility}}``, without a night in the polar summer."""
    night = night_of(location, night_date, config)
    if night is None:
        return {'night_start': None, 'night_end': None, 'objects': {}}
    visibility: dict[str, dict[str, Any]] = {}
    if objects:
        targets = [transients.as_target(item) for item in objects]
        altitude, azimuth = altaz_matrix(targets, night.times, night.site)
        samples = observable_samples(altitude, azimuth, night.constraints)
        separations = moon_separations(targets, _MoonInfo(night.times, night.site))
        for index, item in enumerate(objects):
            hours = float(samples[index].mean()) * night.hours
            # The best moment within the limits, else the highest point of the night
            usable = np.where(samples[index], altitude[index], -90.0) if samples[index].any() else altitude[index]
            best = int(usable.argmax())
            visibility[item['id']] = {
                'observable': hours >= _MIN_OBSERVABLE_HOURS_DSO,
                'hours': round(hours, 1),
                'max_altitude': round(float(altitude[index][best])),
                'best_time': night.times_local[best].isoformat(timespec='minutes'),
                'moon_distance': round(float(separations[index])) if separations is not None else None,
            }
    return {
        'night_start': night.start.isoformat(timespec='seconds'),
        'night_end': night.end.isoformat(timespec='seconds'),
        'objects': visibility,
    }


def tonight(location: dict[str, Any], now: datetime | None = None) -> dict[str, Any]:
    """The list of :func:`skytonight.transients.current`, each object with its visibility tonight.

    ``night`` is the date of the evening, ``night_start`` and ``night_end`` its nautical limits (None
    where the Sun does not go low enough).
    """
    now = now or datetime.now(UTC)
    found = transients.current(now)
    if found['state'] != transients.READY:
        return {**found, 'night': None, 'night_start': None, 'night_end': None}

    config = load_config()
    night_date = current_night_date(location, now)
    key = json.dumps(
        [
            night_date.isoformat(),
            [location.get(name) for name in ('latitude', 'longitude', 'elevation', 'timezone')],
            observing_settings(config, location)[0],
            [(item['id'], item['ra_hours'], item['dec_degrees']) for item in found['objects']],
        ],
        sort_keys=True,
        default=str,
    )
    visibility = _cache.get(key)
    if visibility is None:
        visibility = _cache.put(key, _visibility(found['objects'], location, night_date, config))
    return {
        **found,
        'night': night_date.isoformat(),
        'night_start': visibility['night_start'],
        'night_end': visibility['night_end'],
        'objects': [{**item, **visibility['objects'].get(item['id'], _NOT_VISIBLE)} for item in found['objects']],
    }


# --- What deserves to be pointed out ---------------------------------------------------------

HIGHLIGHT_MAGNITUDE = 13.0
HIGHLIGHT_KINDS = frozenset({transients.SUPERNOVA, transients.NOVA})
_HIGHLIGHT_DAYS = 30
_MOST_HIGHLIGHTS = 3


def is_remarkable(item: dict[str, Any], magnitude_limit: float = HIGHLIGHT_MAGNITUDE) -> bool:
    """A supernova or nova bright enough when it was found, or close enough to become so.

    An object nobody has identified yet is not one: a few are asteroids or artefacts.
    """
    return item['kind'] in HIGHLIGHT_KINDS and (item['magnitude'] <= magnitude_limit or item['nearby'])


def highlights(location: dict[str, Any], now: datetime | None = None) -> list[dict[str, Any]]:
    """The remarkable objects of the last weeks that are observable tonight, the newest first."""
    now = now or datetime.now(UTC)
    recent = [
        item
        for item in tonight(location, now)['objects']
        if is_remarkable(item)
        and item['observable']
        and (now - datetime.fromisoformat(item['news_at'])).days < _HIGHLIGHT_DAYS
    ]
    return sorted(recent, key=lambda item: item['news_at'], reverse=True)[:_MOST_HIGHLIGHTS]
