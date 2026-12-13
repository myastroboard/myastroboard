"""Night context added to a target's altitude-time graph.

The altitude-time popup shows one target's altitude over the night. These helpers add what
the observer needs next to it, from data the application already holds - nothing here is
computed from scratch or fetched from the network:

- the Moon's altitude over the same samples, read from the Moon's own altitude-time file that
  SkyTonight writes for the location in the same calculation run;
- hour-by-hour sky conditions (cloud cover, Pickering seeing, the app-wide observation score)
  for the hours of that night, read from the warm ``astro_weather`` cache.

All functions are pure: the caller loads the files and caches and passes them in.
"""

from datetime import UTC, datetime, timedelta
from typing import Any

from utils.logging_config import get_logger

logger = get_logger(__name__)

# SkyTonight target id of the Moon (see skytonight_bodies); its altitude-time file is
# written for every calculation run because the Moon is always kept among the bodies.
MOON_TARGET_ID = 'body-moon'

# An hourly weather record is kept when it falls within this margin of the graph's span,
# so the first and last partial hours of the night still get their block.
_CONDITIONS_MARGIN = timedelta(minutes=30)


def _parse_utc(value: Any) -> datetime | None:
    """Parse an ISO time into an aware UTC datetime; a naive value is taken as UTC."""
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def _finite_number(value: Any) -> float | None:
    """Return ``value`` as a float when it is a finite number, else None."""
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    number = float(value)
    if number != number or number in (float('inf'), float('-inf')):
        return None
    return number


def moon_altitudes_for(target_data: dict[str, Any], moon_data: dict[str, Any] | None) -> list[float] | None:
    """Return the Moon's altitudes on the target's samples, or None when they cannot match.

    Both files come from the same calculation run and share one time grid. The series is
    only returned when the grids are identical: a file left over from another run (other
    night, other step) would put the Moon at the wrong time, which is worse than no curve.
    The Moon's own graph gets no second Moon curve.
    """
    if not moon_data or target_data.get('target_id') == MOON_TARGET_ID:
        return None
    target_times = target_data.get('times_utc')
    moon_times = moon_data.get('times_utc')
    moon_altitudes = moon_data.get('altitudes')
    if not isinstance(target_times, list) or not target_times or target_times != moon_times:
        return None
    if not isinstance(moon_altitudes, list) or len(moon_altitudes) != len(target_times):
        return None
    values = [_finite_number(value) for value in moon_altitudes]
    if any(value is None for value in values):
        return None
    return [round(value, 2) for value in values if value is not None]


def night_conditions(target_data: dict[str, Any], hourly_rows: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
    """Return the hourly sky conditions covering the graph's time span, oldest first.

    Each entry holds ``time_utc`` (ISO, UTC, no offset - the format of ``times_utc``),
    ``cloud_cover`` (percent), ``seeing`` (Pickering scale, 1 bad - 10 perfect) and
    ``score`` (observation score, 0-10). A value the forecast does not give is None; an
    hour without any of the three is left out, so the graph shows a gap, never a guess.
    """
    times = target_data.get('times_utc')
    if not isinstance(times, list) or not times or not hourly_rows:
        return []
    start = _parse_utc(times[0])
    end = _parse_utc(times[-1])
    if start is None or end is None:
        return []

    by_hour: dict[datetime, dict[str, Any]] = {}
    for row in hourly_rows:
        if not isinstance(row, dict):
            continue
        moment = _parse_utc(row.get('datetime'))
        if moment is None or moment < start - _CONDITIONS_MARGIN or moment > end + _CONDITIONS_MARGIN:
            continue
        entry = {
            'cloud_cover': _finite_number(row.get('cloud_cover')),
            'seeing': _finite_number(row.get('seeing_pickering')),
            'score': _finite_number(row.get('observation_score')),
        }
        if all(value is None for value in entry.values()):
            continue
        by_hour[moment] = entry

    return [{'time_utc': moment.strftime('%Y-%m-%dT%H:%M:%S'), **by_hour[moment]} for moment in sorted(by_hour)]
