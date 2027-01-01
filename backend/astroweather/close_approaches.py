"""Close approaches between the Moon, the planets and bright stars, and what the Moon hides, for one place.

Three kinds of approach are searched, each down to its exact moment (closest apparent separation seen
from the location, parallax included):

- two planets within 5 deg, and a planet within 1.5 deg of one of the four first-magnitude stars of
  the zodiac (Aldebaran, Regulus, Spica, Antares);
- the Moon within 3 deg of a planet, or within 1 deg of one of those four stars;
- the Moon passing in front of a planet or of a star of magnitude 3.0 or brighter
  (``catalogues/occultation_stars.json``): the disappearance and the reappearance.

The closest moment often falls in daylight, so each approach also gives the best time to look: in the
night around it, with both objects at least 5 deg high and the Sun below -6 deg.

Positions come from Astronomy Engine, as in the Planets tab. Compared with JPL DE421 over 2027 and 2028,
from Paris, Cape Town and Reykjavik, separations agree to 11 arcsec and the 42 contacts of a star with
the Moon's edge to 14 seconds; the relief of that edge, ignored here, adds a few seconds.
"""

import json
import math
import os
from collections.abc import Callable
from dataclasses import dataclass
from functools import lru_cache
from typing import Any

import numpy as np
from astronomy import (
    KM_PER_AU,
    BaryState,
    Body,
    Equator,
    HorizonFromVector,
    Observer,
    Refraction,
    RotateVector,
    Rotation_EQJ_HOR,
    Time,
    Vector,
)

from astroweather.planets_tonight import MOON_RADIUS_KM, NIGHT_SUN_ALTITUDE_DEG, altitude
from utils.logging_config import get_logger
from utils.request_activity import yield_to_requests

logger = get_logger(__name__)

_STARS_FILE = os.path.join(os.path.dirname(os.path.dirname(__file__)), 'catalogues', 'occultation_stars.json')

# An approach counts when it comes closer than this.
PLANET_PLANET_LIMIT_DEG = 5.0
PLANET_STAR_LIMIT_DEG = 1.5
MOON_PLANET_LIMIT_DEG = 3.0
MOON_STAR_LIMIT_DEG = 1.0
FIRST_MAGNITUDE = 1.5
# At the best time to look, the Moon may already be further from a planet: still a pair up to there.
MOON_PLANET_VIEW_LIMIT_DEG = 5.0
# Worth a special look: both seen with the naked eye, closer than this at the best time.
REMARKABLE_SEPARATION_DEG = 1.0
NAKED_EYE_PLANETS = frozenset({'Mercury', 'Venus', 'Mars', 'Jupiter', 'Saturn'})
# An object counts as up above this altitude, the limit of the other planetary events.
MIN_ALTITUDE_DEG = 5.0
# A star or planet passing this close to the Moon's edge may miss it: relief, position error.
GRAZE_MARGIN_DEG = 20.0 / 3600.0

_LIGHT_AU_PER_DAY = 173.1446326846693
_MOON_STEP_DAYS = 2.0 / 24.0
_PLANET_STEP_DAYS = 1.0
# The Moon covers 1.2 deg in one step at most: an approach under a limit shows up under limit + this.
_MOON_STEP_MARGIN_DEG = 1.2
_VIEW_STEP_DAYS = 10.0 / 1440.0
_VIEW_REACH_DAYS = 0.5
# How much wider than the closest visible moment the best one may be, to gain altitude.
_VIEW_TOLERANCE_DEG = 0.1
_GOLDEN = (math.sqrt(5.0) - 1.0) / 2.0
_SECOND_DAYS = 1.0 / 86400.0
# Longer than any occultation: half of one, seen from a place that the Earth's rotation carries along.
_OCCULTATION_REACH_DAYS = 2.0 / 24.0

Direction3 = tuple[float, float, float]


@dataclass(frozen=True)
class SkyObject:
    """The Moon, a planet or a star."""

    name: str
    body: Body | None = None  # None for a star
    magnitude: float | None = None  # stars only
    position: Direction3 = (0.0, 0.0, 0.0)  # stars only: J2000 direction at epoch J2000.0
    motion_per_day: Direction3 = (0.0, 0.0, 0.0)  # stars only: proper motion, per day

    @property
    def naked_eye(self) -> bool:
        """Whether it stands out without any instrument."""
        if self.body is None:
            return self.magnitude is not None and self.magnitude < FIRST_MAGNITUDE
        return self.body == Body.Moon or self.name in NAKED_EYE_PLANETS


MOON = SkyObject('Moon', Body.Moon)
PLANETS = tuple(
    SkyObject(name, body)
    for name, body in (
        ('Mercury', Body.Mercury),
        ('Venus', Body.Venus),
        ('Mars', Body.Mars),
        ('Jupiter', Body.Jupiter),
        ('Saturn', Body.Saturn),
        ('Uranus', Body.Uranus),
        ('Neptune', Body.Neptune),
    )
)


def star_from_catalogue(entry: dict[str, Any]) -> SkyObject:
    """A star of ``occultation_stars.json`` as a direction and its daily change."""
    ra, dec = math.radians(entry['ra_deg']), math.radians(entry['dec_deg'])
    per_day = math.radians(1.0 / 3.6e6) / 365.25
    pm_ra, pm_dec = entry['pm_ra_mas_yr'] * per_day, entry['pm_dec_mas_yr'] * per_day
    east = (-math.sin(ra), math.cos(ra), 0.0)
    north = (-math.sin(dec) * math.cos(ra), -math.sin(dec) * math.sin(ra), math.cos(dec))
    return SkyObject(
        entry['name'],
        magnitude=entry['magnitude'],
        position=(math.cos(dec) * math.cos(ra), math.cos(dec) * math.sin(ra), math.sin(dec)),
        motion_per_day=(
            pm_ra * east[0] + pm_dec * north[0],
            pm_ra * east[1] + pm_dec * north[1],
            pm_ra * east[2] + pm_dec * north[2],
        ),
    )


@lru_cache(maxsize=1)
def load_stars() -> tuple[SkyObject, ...]:
    """The bright stars the Moon can hide; none when the catalogue cannot be read."""
    try:
        with open(_STARS_FILE, encoding='utf-8') as handle:
            return tuple(star_from_catalogue(entry) for entry in json.load(handle)['stars'])
    except (OSError, ValueError, KeyError, TypeError) as error:
        logger.error(f'Could not read the catalogue of bright stars: {error}')
        return ()


def _unit(x: float, y: float, z: float) -> Direction3:
    length = math.sqrt(x * x + y * y + z * z)
    return (x / length, y / length, z / length)


def direction(target: SkyObject, t: Time, observer: Observer) -> Direction3:
    """Apparent direction of ``target`` from the location (J2000 axes): light time, aberration, parallax."""
    if target.body is not None:
        seen = Equator(target.body, t, observer, False, True).vec
        return _unit(seen.x, seen.y, seen.z)
    earth = BaryState(Body.Earth, t)
    place, motion = target.position, target.motion_per_day
    return _unit(
        place[0] + motion[0] * t.tt + earth.vx / _LIGHT_AU_PER_DAY,
        place[1] + motion[1] * t.tt + earth.vy / _LIGHT_AU_PER_DAY,
        place[2] + motion[2] * t.tt + earth.vz / _LIGHT_AU_PER_DAY,
    )


def _angle_deg(a: Direction3, b: Direction3) -> float:
    """Angle between two directions, exact for the small ones too."""
    cross = (a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0])
    return math.degrees(math.atan2(math.hypot(*cross), a[0] * b[0] + a[1] * b[1] + a[2] * b[2]))


def separation_deg(a: SkyObject, b: SkyObject, t: Time, observer: Observer) -> float:
    """Apparent angle between two objects seen from the location."""
    return _angle_deg(direction(a, t, observer), direction(b, t, observer))


def altitude_deg(target: SkyObject, t: Time, observer: Observer) -> float:
    """Apparent altitude of ``target`` (standard refraction)."""
    x, y, z = direction(target, t, observer)
    horizontal = RotateVector(Rotation_EQJ_HOR(t, observer), Vector(x, y, z, t))
    return HorizonFromVector(horizontal, Refraction.Normal).lat


def _is_dark(t: Time, observer: Observer) -> bool:
    return altitude(Body.Sun, observer, t, Refraction.Airless) < NIGHT_SUN_ALTITUDE_DEG


def _minimum(value: Callable[[Time], float], low: Time, high: Time, precision_days: float) -> Time:
    """Time of the minimum of ``value`` between two times around it (golden-section search)."""
    left, span = low, high.ut - low.ut
    a, b = left.AddDays(span * (1.0 - _GOLDEN)), left.AddDays(span * _GOLDEN)
    value_a, value_b = value(a), value(b)
    while span > precision_days:
        span *= _GOLDEN
        if value_a < value_b:
            b, value_b = a, value_a
            a = left.AddDays(span * (1.0 - _GOLDEN))
            value_a = value(a)
        else:
            left, a, value_a = a, b, value_b
            b = left.AddDays(span * _GOLDEN)
            value_b = value(b)
    return left.AddDays(span / 2.0)


def _crossing(value: Callable[[Time], float], inside: Time, outside: Time) -> Time:
    """Time when ``value`` changes sign between ``inside`` (negative) and ``outside``, to half a second."""
    while abs(outside.ut - inside.ut) > _SECOND_DAYS / 2.0:
        middle = inside.AddDays((outside.ut - inside.ut) / 2.0)
        if value(middle) < 0.0:
            inside = middle
        else:
            outside = middle
    return inside


def best_view(a: SkyObject, b: SkyObject, closest: Time, limit_deg: float, observer: Observer) -> dict[str, Any] | None:
    """When to look at the pair in the night around ``closest``, while it is under ``limit_deg``.

    The closest visible moment, or a higher one when the gap barely differs. None when it cannot be
    seen from here.
    """
    seen: list[tuple[float, float, Time]] = []
    for step in range(round(-_VIEW_REACH_DAYS / _VIEW_STEP_DAYS), round(_VIEW_REACH_DAYS / _VIEW_STEP_DAYS) + 1):
        t = closest.AddDays(step * _VIEW_STEP_DAYS)
        if not _is_dark(t, observer):
            continue
        height = altitude_deg(a, t, observer)
        if height >= MIN_ALTITUDE_DEG:
            height = min(height, altitude_deg(b, t, observer))
        if height >= MIN_ALTITUDE_DEG:
            gap = separation_deg(a, b, t, observer)
            if gap < limit_deg:
                seen.append((gap, height, t))
    if not seen:
        return None
    limit = min(gap for gap, _height, _t in seen) + _VIEW_TOLERANCE_DEG
    gap, height, t = max((entry for entry in seen if entry[0] <= limit), key=lambda entry: entry[1])
    return {'time': t, 'separation_deg': gap, 'altitude_deg': height}


def _moon_radius_deg(t: Time, observer: Observer) -> float:
    return math.degrees(math.asin(MOON_RADIUS_KM / (Equator(Body.Moon, t, observer, False, True).dist * KM_PER_AU)))


def _contact(target: SkyObject, t: Time, observer: Observer) -> dict[str, Any]:
    """One contact with the Moon's edge: its time, altitude, whether it can be seen, lit or dark edge."""
    moon, star, sun = (direction(item, t, observer) for item in (MOON, target, SkyObject('Sun', Body.Sun)))
    # The edge is lit on the side of the Sun: compare both directions in the plane of the sky.
    towards_star = [star[i] - moon[i] for i in range(3)]
    along = sum(sun[i] * moon[i] for i in range(3))
    towards_sun = [sun[i] - along * moon[i] for i in range(3)]
    height = altitude_deg(target, t, observer)
    return {
        'time': t,
        'altitude_deg': height,
        'visible': height >= MIN_ALTITUDE_DEG and _is_dark(t, observer),
        'limb': 'lit' if sum(x * y for x, y in zip(towards_star, towards_sun, strict=True)) > 0.0 else 'dark',
    }


def occultation(target: SkyObject, closest: Time, observer: Observer) -> dict[str, Any] | None:
    """The Moon passing in front of ``target`` around ``closest``, seen or not; None when it passes beside it.

    The times are those of the centre of a planet.
    """

    def gap(t: Time) -> float:
        return separation_deg(MOON, target, t, observer) - _moon_radius_deg(t, observer)

    depth = -gap(closest)
    if depth <= 0.0:
        return None
    return {
        'disappearance': _contact(target, _crossing(gap, closest, closest.AddDays(-_OCCULTATION_REACH_DAYS)), observer),
        'reappearance': _contact(target, _crossing(gap, closest, closest.AddDays(_OCCULTATION_REACH_DAYS)), observer),
        'grazing': depth < GRAZE_MARGIN_DEG,
    }


class _Sampler:
    """Directions of every object on a regular grid of times, to spot the approaches."""

    def __init__(self, observer: Observer, start: Time, days: float):
        self.observer = observer
        self.start = start
        self.days = days
        self._daily: dict[str, np.ndarray] = {}

    def times(self, step: float) -> np.ndarray:
        return np.arange(0.0, self.days + step, step)

    def _exact(self, target: SkyObject, step: float) -> np.ndarray:
        rows = [direction(target, self.start.AddDays(float(day)), self.observer) for day in self.times(step)]
        yield_to_requests()
        return np.array(rows)

    def directions(self, target: SkyObject, step: float) -> np.ndarray:
        """One direction per time. All but the Moon move slowly: computed once a day, then interpolated."""
        if target.body == Body.Moon:
            return self._exact(target, step)
        if target.name not in self._daily:
            self._daily[target.name] = self._exact(target, _PLANET_STEP_DAYS)
        daily = self._daily[target.name]
        if step == _PLANET_STEP_DAYS:
            return daily
        days, wanted = self.times(_PLANET_STEP_DAYS), self.times(step)
        return np.stack([np.interp(wanted, days, daily[:, axis]) for axis in range(3)], axis=1)


def _gaps_deg(a: np.ndarray, b: np.ndarray) -> np.ndarray:
    """Angle between two series of directions."""
    return np.degrees(np.arctan2(np.linalg.norm(np.cross(a, b), axis=1), np.einsum('ij,ij->i', a, b)))


def _find_pair(
    a: SkyObject, b: SkyObject, gaps: np.ndarray, step: float, margin: float, limit: float, sampler: _Sampler
) -> list[dict[str, Any]]:
    """Every approach of ``a`` and ``b`` under ``limit``: closest moment, and when the pair is under the limit."""
    found: list[dict[str, Any]] = []
    for index in range(1, len(gaps) - 1):
        if gaps[index] >= limit + margin or gaps[index] > gaps[index - 1] or gaps[index] >= gaps[index + 1]:
            continue
        around = [sampler.start.AddDays((index + side) * step) for side in (-1, 1)]
        closest = _minimum(
            lambda t: separation_deg(a, b, t, sampler.observer), around[0], around[1], step * _SECOND_DAYS * 60.0
        )
        gap = separation_deg(a, b, closest, sampler.observer)
        if gap >= limit:
            continue
        ends: list[Time] = []
        for side, edge in ((-1, 0), (1, len(gaps) - 1)):
            outside = index + side
            while outside != edge and gaps[outside] < limit:
                outside += side
            end = sampler.start.AddDays(outside * step)
            # Still under the limit at the edge of the search: it goes on beyond
            if gaps[outside] >= limit:
                end = _crossing(lambda t: separation_deg(a, b, t, sampler.observer) - limit, closest, end)
            ends.append(end)
        found.append(
            {
                'a': a,
                'b': b,
                'time': closest,
                'separation_deg': gap,
                'limit_deg': limit,
                'from': ends[0],
                'to': ends[1],
            }
        )
    return found


def find_approaches(observer: Observer, start: Time, days: float) -> list[dict[str, Any]]:
    """Approaches and occultations in the ``days`` after ``start``, in no particular order.

    Each has ``a``, ``b`` (:class:`SkyObject`), ``time`` and ``separation_deg`` of the closest moment,
    ``from`` / ``to`` (when the pair is under its limit), ``view`` (:func:`best_view`) and
    ``occultation`` (:func:`occultation`). One whose closest moment has just passed is included when it
    can still be watched. Two planets, or the Moon and a planet, are listed even when nothing of it can
    be seen from here; with a star, only what can be seen is.
    """
    sampler = _Sampler(observer, start.AddDays(-1.0), days + 1.0)
    stars = load_stars()
    bright = [star for star in stars if star.naked_eye]
    found: list[dict[str, Any]] = []

    for index, planet in enumerate(PLANETS):
        others = [(other, PLANET_PLANET_LIMIT_DEG) for other in PLANETS[index + 1 :]]
        others += [(star, PLANET_STAR_LIMIT_DEG) for star in bright]
        track = sampler.directions(planet, _PLANET_STEP_DAYS)
        for other, limit in others:
            gaps = _gaps_deg(track, sampler.directions(other, _PLANET_STEP_DAYS))
            found += _find_pair(planet, other, gaps, _PLANET_STEP_DAYS, limit, limit, sampler)

    moon_track = sampler.directions(MOON, _MOON_STEP_DAYS)
    for target in (*PLANETS, *stars):
        # A faint star only matters when the Moon covers it: under its largest radius.
        limit = MOON_PLANET_LIMIT_DEG if target.body else MOON_STAR_LIMIT_DEG if target.naked_eye else 0.3
        gaps = _gaps_deg(moon_track, sampler.directions(target, _MOON_STEP_DAYS))
        found += _find_pair(MOON, target, gaps, _MOON_STEP_DAYS, _MOON_STEP_MARGIN_DEG, limit, sampler)

    kept: list[dict[str, Any]] = []
    for approach in found:
        yield_to_requests()
        a, b, closest = approach['a'], approach['b'], approach['time']
        hidden = occultation(b, closest, observer) if a is MOON else None
        if hidden and not (hidden['disappearance']['visible'] or hidden['reappearance']['visible']):
            hidden = None
        star = b.body is None
        if star and a is MOON and not b.naked_eye and hidden is None:
            continue
        view_limit = MOON_PLANET_VIEW_LIMIT_DEG if a is MOON and not star else approach['limit_deg']
        view = best_view(a, b, closest, view_limit, observer)
        if star and hidden is None and view is None:
            continue
        moments = [closest] + ([view['time']] if view else []) + ([hidden['reappearance']['time']] if hidden else [])
        if max(moment.ut for moment in moments) >= start.ut:
            kept.append({**approach, 'occultation': hidden, 'view': view})
    return kept


def is_remarkable(approach: dict[str, Any]) -> bool:
    """Whether an approach deserves a special look from here, with the naked eye or a small instrument."""
    if not (approach['a'].naked_eye and approach['b'].naked_eye):
        return False
    if approach['occultation']:
        return True
    view = approach['view']
    # The Moon brushes a star every month for years on end: only hiding it is an occasion
    if view is None or (approach['a'] is MOON and approach['b'].body is None):
        return False
    return view['separation_deg'] < REMARKABLE_SEPARATION_DEG
