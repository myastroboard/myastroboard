"""Year visibility heatmap - many fixed targets over the next 52 weeks.

Answers "which of my targets is worth shooting, and when?" at a glance: one row per target,
one column per week, each cell the hours the target spends in the observable band during
astronomical darkness on that week's sampled night. Columns holding a Full Moon are flagged,
so the bright fortnights show as vertical bands.

Built on the visibility calendar's engine (:mod:`observation.visibility_calendar`): the
Sun / Moon grid of a night is built once and every target is folded through it with O(1)
trig, so 60 targets cost the same 52 grids as one. The gates (altitude band, airmass,
custom horizon) are the live SkyTonight calculator's, so the heatmap never disagrees with
what SkyTonight reports for tonight.

Fixed (deep-sky) targets only: a planet or comet moves over a year, so a fixed-RA row would
be meaningless; those are listed as unsupported, never plotted.

Results are cached in a small bounded in-process LRU keyed on the location's geometry, the
start date, the targets and the constraints - like the per-target calendar, deliberately
not a scheduler job (the key space is any target list x any location).
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date, timedelta
from typing import Any

from observation import visibility_calendar
from skytonight import skytonight_targets
from utils.logging_config import get_logger
from utils.lru_cache import LruCache

logger = get_logger(__name__)

HEATMAP_WEEKS = 52
# Rows per request. Each row is cheap; the cap keeps the response and the grid readable.
MAX_TARGETS = 60
# A week's column is flagged when a Full Moon falls within half a week of its sampled night,
# so each lunation flags exactly one column.
_FULL_MOON_HALF_WINDOW_DAYS = 3

_MAX_CACHE_ENTRIES = 32
_heatmap_cache = LruCache(_MAX_CACHE_ENTRIES)
# Night grids depend only on (site, date), never on the targets: keeping two years' worth
# lets the Wishlist and the DSO list share them, so only the first list of the day pays.
_MAX_CONTEXT_ENTRIES = 2 * HEATMAP_WEEKS + 8
_context_cache = LruCache(_MAX_CONTEXT_ENTRIES)


def clear_cache() -> None:
    """Drop every cached heatmap and night grid (used by tests and after a location edit)."""
    _heatmap_cache.clear()
    _context_cache.clear()


def _night_context(location: dict[str, Any], night: date) -> dict[str, Any]:
    """The Sun / Moon grid of ``night`` at ``location``, built once per site and date."""
    key = (visibility_calendar.location_cache_signature(location), night.isoformat())
    cached = _context_cache.get(key)
    if cached is not None:
        return cached
    lat_deg, lon_deg, timezone_name, _horizon = visibility_calendar.location_geometry(location)
    return _context_cache.put(key, visibility_calendar.build_night_context(lat_deg, lon_deg, timezone_name, night))


def sample_dates(start: date, weeks: int = HEATMAP_WEEKS) -> list[date]:
    """The sampled night of each week: ``start``, then every seventh day."""
    return [start + timedelta(days=7 * index) for index in range(max(1, int(weeks)))]


def full_moon_flags(dates: Sequence[date], full_moons: Sequence[date]) -> list[bool]:
    """For each sampled night, whether a Full Moon falls within half a week of it."""
    window = timedelta(days=_FULL_MOON_HALF_WINDOW_DAYS)
    return [any(abs(full - night) <= window for full in full_moons) for night in dates]


def resolve_dataset_targets(identifiers: Sequence[str]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Resolve catalogue ids or names against the SkyTonight dataset only.

    Returns ``(placed, unsupported)``: fixed targets with coordinates, in input order and
    without duplicates; and the rest, each with ``name`` and ``reason`` (``moving_target``
    or ``not_found``). No SIMBAD fallback here: a batch of unknown names must not turn
    into a burst of network calls.
    """
    placed: list[dict[str, Any]] = []
    unsupported: list[dict[str, Any]] = []
    seen: set[str] = set()
    # The DSO table sends target ids: index them once instead of a full name scan per id.
    dataset = skytonight_targets.load_targets_dataset()
    by_id = {target.target_id: target for target in (dataset.get('targets', []) if isinstance(dataset, dict) else [])}
    for identifier in identifiers:
        match = by_id.get(identifier) or skytonight_targets.find_target(identifier)
        if match is None:
            unsupported.append({'name': identifier, 'reason': 'not_found'})
            continue
        if match.target_id in seen:
            continue
        seen.add(match.target_id)
        name = match.preferred_name or identifier
        if match.category in ('bodies', 'comets') or match.coordinates is None:
            reason = 'not_found' if match.coordinates is None else 'moving_target'
            unsupported.append({'name': name, 'reason': reason})
            continue
        placed.append(
            {
                'id': match.target_id,
                'name': name,
                'ra_deg': match.coordinates.ra_hours * 15.0,
                'dec_deg': match.coordinates.dec_degrees,
            }
        )
    return placed, unsupported


def _best_week(hours: Sequence[float | None]) -> int | None:
    """Index of the week with the most observable hours (earliest on a tie), None if none."""
    best_index: int | None = None
    best_value = 0.0
    for index, value in enumerate(hours):
        if value is not None and value > best_value:
            best_index, best_value = index, value
    return best_index


def build_heatmap(
    targets: Sequence[dict[str, Any]],
    location: dict[str, Any],
    start: date,
    full_moons: Sequence[date],
    weeks: int = HEATMAP_WEEKS,
) -> dict[str, Any]:
    """Weekly observable hours for each fixed target over ``weeks`` weeks from ``start``.

    Each target is a dict with ``id``, ``name``, ``ra_deg`` and ``dec_deg`` (already resolved;
    the caller filters out moving or unresolved targets). Returns::

        {
            'weeks': [{'date', 'full_moon', 'moon_illumination_pct', 'dark_hours'}, ...],
            'rows': [{'id', 'name', 'hours', 'moonless_hours', 'best_week'}, ...],
            'max_hours': float,
            'constraints': {'altitude_min', 'altitude_max'},
        }

    A night whose grid could not be built leaves ``None`` in that column for every row - a
    gap, never a zero that would read as "not visible".
    """
    nights = sample_dates(start, weeks)
    alt_min, alt_max = visibility_calendar.observing_constraints()
    _lat, _lon, _tz, horizon_profile = visibility_calendar.location_geometry(location)

    placed = [
        (str(target.get('id') or ''), str(target.get('name') or ''), float(target['ra_deg']), float(target['dec_deg']))
        for target in targets[:MAX_TARGETS]
        if target.get('ra_deg') is not None and target.get('dec_deg') is not None
    ]

    cache_key = (
        visibility_calendar.location_cache_signature(location),
        start.isoformat(),
        len(nights),
        alt_min,
        alt_max,
        tuple(placed),
        tuple(full.isoformat() for full in full_moons),
    )
    cached = _heatmap_cache.get(cache_key)
    if cached is not None:
        return cached

    flags = full_moon_flags(nights, full_moons)
    if not placed:
        # Nothing to plot: the week axis alone, without paying for 52 night grids.
        return {
            'weeks': [
                {'date': night.isoformat(), 'full_moon': flag, 'moon_illumination_pct': None, 'dark_hours': None}
                for night, flag in zip(nights, flags, strict=True)
            ],
            'rows': [],
            'max_hours': 0.0,
            'constraints': {'altitude_min': alt_min, 'altitude_max': alt_max},
        }

    week_rows: list[dict[str, Any]] = []
    hours: list[list[float | None]] = [[] for _ in placed]
    moonless: list[list[float | None]] = [[] for _ in placed]

    with visibility_calendar.epoch_guard(nights[-1].year):
        for index, night in enumerate(nights):
            try:
                context = _night_context(location, night)
            except Exception as exc:
                logger.warning(f'Visibility heatmap sample failed on {night}: {exc}')
                week_rows.append(
                    {
                        'date': night.isoformat(),
                        'full_moon': flags[index],
                        'moon_illumination_pct': None,
                        'dark_hours': None,
                    }
                )
                for row_index in range(len(placed)):
                    hours[row_index].append(None)
                    moonless[row_index].append(None)
                continue

            dark_hours, _moonless_dark = visibility_calendar.context_dark_hours(context)
            week_rows.append(
                {
                    'date': night.isoformat(),
                    'full_moon': flags[index],
                    'moon_illumination_pct': round(float(context['moon_illumination_pct']), 1),
                    'dark_hours': round(dark_hours, 2),
                }
            )
            for row_index, (_id, _name, ra_deg, dec_deg) in enumerate(placed):
                sample = visibility_calendar.sample_target_in_context(
                    context, ra_deg, dec_deg, alt_min, alt_max, horizon_profile
                )
                hours[row_index].append(sample['observable_hours'])
                moonless[row_index].append(sample['moonless_observable_hours'])

    rows = [
        {
            'id': target_id,
            'name': name,
            'hours': hours[row_index],
            'moonless_hours': moonless[row_index],
            'best_week': _best_week(hours[row_index]),
        }
        for row_index, (target_id, name, _ra, _dec) in enumerate(placed)
    ]
    max_hours = max((value for row in hours for value in row if value is not None), default=0.0)

    return _heatmap_cache.put(
        cache_key,
        {
            'weeks': week_rows,
            'rows': rows,
            'max_hours': round(max_hours, 2),
            'constraints': {'altitude_min': alt_min, 'altitude_max': alt_max},
        },
    )
