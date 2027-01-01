"""How good the night is for each planet: the forecast seeing, and the height of the planet.

Fine detail on a planet depends on the steadiness of the air far more than on the Moon or on light
pollution, so this score ignores both. It takes the 7Timer seeing (``seeing_forecast_7timer``), a
class every three hours, as the seeing overhead, and lowers it towards the horizon with the airmass to
the power 0.6, the law of Kolmogorov turbulence. The result, in arcseconds, becomes a score from 0
(3 arcsec) to 10 (0.6 arcsec) on a logarithmic scale: halving the blur always gains the same.

It is an indication: the forecast is a coarse model that knows nothing of the local relief, of the heat
of a roof or of the telescope itself.
"""

import math
from datetime import UTC, datetime, timedelta
from typing import Any

from astronomy import Observer, Time

from astroweather.planet_physical import PLANETS
from astroweather.planets_tonight import MIN_USEFUL_ALTITUDE_DEG, altitude

# Middle of each 7Timer seeing class, in arcseconds; the limit itself for the two open ones.
SEEING_CLASS_ARCSEC = {1: 0.5, 2: 0.625, 3: 0.875, 4: 1.125, 5: 1.375, 6: 1.75, 7: 2.25, 8: 2.5}
BEST_SEEING_ARCSEC = 0.6
WORST_SEEING_ARCSEC = 3.0
# 7Timer cloud class from which the sky counts as covered (69 % and more).
CLOUDY_CLASS = 7
_STEP = timedelta(minutes=15)
# A forecast point speaks for the hours around it, up to half of the 3-hour step.
_FORECAST_REACH = timedelta(minutes=90)


def airmass(altitude_deg: float) -> float:
    """Relative airmass at an apparent altitude (Kasten & Young 1989), good down to the horizon."""
    return 1.0 / (math.sin(math.radians(altitude_deg)) + 0.50572 * (altitude_deg + 6.07995) ** -1.6364)


def seeing_at(zenith_arcsec: float, altitude_deg: float) -> float:
    """Seeing (arcsec) towards an object ``altitude_deg`` high."""
    return zenith_arcsec * airmass(altitude_deg) ** 0.6


def score(seeing_arcsec: float) -> float:
    """Score out of 10 of a seeing in the direction of the planet."""
    value = math.log(WORST_SEEING_ARCSEC / seeing_arcsec) / math.log(WORST_SEEING_ARCSEC / BEST_SEEING_ARCSEC)
    return round(10.0 * min(1.0, max(0.0, value)), 1)


def _forecast_points(report: dict[str, Any] | None) -> list[tuple[datetime, int, bool]]:
    """``(time, seeing class, covered sky)`` of the usable points of the cached forecast."""
    points = []
    for point in (report or {}).get('forecast') or []:
        try:
            when = datetime.fromisoformat(point['time'])
            seeing = int(point['seeing'])
        except KeyError, TypeError, ValueError:
            continue
        if seeing in SEEING_CLASS_ARCSEC and when.tzinfo is not None:
            points.append((when, seeing, (point.get('cloudcover') or 0) >= CLOUDY_CLASS))
    return points


def _best_moment(
    planet: dict[str, Any], points: list[tuple[datetime, int, bool]], observer: Observer, now: datetime
) -> dict[str, Any] | None:
    """The best moment left tonight for one planet, one with a clear sky first."""
    if not planet.get('visible'):
        return None
    when = max(datetime.fromisoformat(planet['visible_from']), now)
    last = datetime.fromisoformat(planet['visible_to'])
    best: tuple[tuple[bool, float], dict[str, Any]] | None = None
    while when <= last:
        moment, seeing, covered = min(points, key=lambda point: abs(point[0] - when))
        height = altitude(
            PLANETS[planet['id']].body, observer, Time.Make(when.year, when.month, when.day, when.hour, when.minute, 0)
        )
        if abs(moment - when) <= _FORECAST_REACH and height >= MIN_USEFUL_ALTITUDE_DEG:
            arcsec = seeing_at(SEEING_CLASS_ARCSEC[seeing], height)
            rank = (not covered, -arcsec)
            if best is None or rank > best[0]:
                best = (
                    rank,
                    {
                        'score': score(arcsec),
                        'time': when.astimezone(UTC).strftime('%Y-%m-%dT%H:%M:00Z'),
                        'altitude_deg': round(height, 1),
                        'seeing_arcsec': round(arcsec, 1),
                        'cloudy': covered,
                    },
                )
        when += _STEP
    return best[1] if best else None


def planetary_scores(
    planets: list[dict[str, Any]],
    seeing_report: dict[str, Any] | None,
    latitude: float,
    longitude: float,
    elevation: float = 0.0,
    now: datetime | None = None,
) -> dict[str, dict[str, Any] | None]:
    """Best moment of each planet of ``planets_tonight``: ``score``, ``time``, ``altitude_deg``,
    ``seeing_arcsec`` and ``cloudy``, or None for one too low or when no forecast covers it."""
    points = _forecast_points(seeing_report)
    if not points:
        return {planet['id']: None for planet in planets}
    observer = Observer(latitude, longitude, elevation)
    reference = now if now is not None else datetime.now(UTC)
    return {planet['id']: _best_moment(planet, points, observer, reference) for planet in planets}
