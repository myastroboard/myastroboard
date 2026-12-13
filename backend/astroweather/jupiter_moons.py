"""Jupiter's Galilean moons: positions beside the disc and their phenomena (transits, shadows,
eclipses, occultations).

Moon positions come from Astronomy Engine (``JupiterMoons``, the E5 theory of Lieske 1998), and
the geometry follows JPL Horizons' satellite visibility codes:

- times are contact times, limb to limb (the first and the last moment any part of the moon
  touches the disc or the shadow), with the equatorial radii of Jupiter and of the moon;
- light time is applied (the Jovian system is seen as it was when its light left it);
- Jupiter's umbra is the true cone cast by the Sun; the penumbra is ignored.

Checked against JPL Horizons for 2026-12-13 to 2026-12-16: every transit, occultation and
eclipse contact agrees to within 2 minutes, and so does every shadow transit (Horizons seen
from the Sun) (see ``tests/astroweather/test_jupiter_moons.py``).
"""

import math
from typing import Any

from astronomy import (
    CALLISTO_RADIUS_KM,
    EUROPA_RADIUS_KM,
    GANYMEDE_RADIUS_KM,
    IO_RADIUS_KM,
    JUPITER_EQUATORIAL_RADIUS_KM,
    KM_PER_AU,
    Body,
    JupiterMoons,
    StateVector,
    Time,
)

from astroweather.planet_physical import PLANETS, light_time_state, pole_vector

MOONS: tuple[tuple[str, float], ...] = (
    ('io', IO_RADIUS_KM),
    ('europa', EUROPA_RADIUS_KM),
    ('ganymede', GANYMEDE_RADIUS_KM),
    ('callisto', CALLISTO_RADIUS_KM),
)
PHENOMENA = ('transit', 'shadow', 'occultation', 'eclipse')

# Solar radius used for the umbral cone (IAU 2015 nominal value).
_SUN_RADIUS_KM = 695700.0
_JUPITER_RADIUS_AU = JUPITER_EQUATORIAL_RADIUS_KM / KM_PER_AU
# Sampling step and bisection precision of the phenomenon search.
_SEARCH_STEP_DAYS = 2.0 / 1440.0
_SEARCH_PRECISION_DAYS = 5.0 / 86400.0

Vec = tuple[float, float, float]


def _dot(a: Vec, b: Vec) -> float:
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def _length(a: Vec) -> float:
    return math.sqrt(_dot(a, a))


def _unit_vector(a: Vec) -> Vec:
    length = _length(a)
    return (a[0] / length, a[1] / length, a[2] / length)


def _offsets(moon: Vec, axis: Vec) -> tuple[float, float]:
    """Distance of ``moon`` along the unit ``axis``, and its distance from that axis (same units)."""
    along = _dot(moon, axis)
    across = (moon[0] - along * axis[0], moon[1] - along * axis[1], moon[2] - along * axis[2])
    return along, _length(across)


def _system(t: Time) -> tuple[Vec, Vec, dict[str, Vec]]:
    """Unit line of sight Earth -> Jupiter, Sun -> Jupiter vector (AU), and jovicentric moons (AU)."""
    emitted, geo, helio = light_time_state(Body.Jupiter, t)
    distance = geo.Length()
    sight = (geo.x / distance, geo.y / distance, geo.z / distance)
    info = JupiterMoons(emitted)
    states: dict[str, StateVector] = {
        'io': info.io,
        'europa': info.europa,
        'ganymede': info.ganymede,
        'callisto': info.callisto,
    }
    moons = {name: (state.x, state.y, state.z) for name, state in states.items()}
    return sight, (helio.x, helio.y, helio.z), moons


def phenomena_states(t: Time) -> dict[str, dict[str, bool]]:
    """For each moon, which phenomena are in progress at ``t`` (as seen from Earth)."""
    sight, sun_to_jupiter, moons = _system(t)
    sun_distance = _length(sun_to_jupiter)
    sunward = (sun_to_jupiter[0] / sun_distance, sun_to_jupiter[1] / sun_distance, sun_to_jupiter[2] / sun_distance)
    states: dict[str, dict[str, bool]] = {}
    for name, radius_km in MOONS:
        moon = moons[name]
        moon_radius = radius_km / KM_PER_AU
        along, across = _offsets(moon, sight)
        touching_disc = across < _JUPITER_RADIUS_AU + moon_radius
        along_sun, across_sun = _offsets(moon, sunward)
        # The umbra narrows behind Jupiter: radius R - x (R_sun - R) / d at a distance x behind it.
        umbra = _JUPITER_RADIUS_AU - along_sun * (_SUN_RADIUS_KM / KM_PER_AU - _JUPITER_RADIUS_AU) / sun_distance
        states[name] = {
            'transit': touching_disc and along < 0.0,
            'occultation': touching_disc and along > 0.0,
            'shadow': along_sun < 0.0 and across_sun < _JUPITER_RADIUS_AU + moon_radius,
            'eclipse': along_sun > 0.0 and across_sun < umbra + moon_radius,
        }
    return states


def moon_positions(t: Time) -> list[dict[str, Any]]:
    """Each moon's offset from Jupiter's centre on the sky, in Jupiter equatorial radii.

    The axes are Jupiter's own, as charts of the moons draw them: ``x`` along its projected
    equator, positive on the eastern side of the sky; ``y`` along its projected north pole.
    ``in_front`` tells whether the moon is nearer to us than Jupiter.
    """
    emitted, _geo, _helio = light_time_state(Body.Jupiter, t)
    sight, _sun, moons = _system(t)
    pole = pole_vector(PLANETS['jupiter'], emitted)
    along = _dot(pole, sight)
    north = _unit_vector((pole[0] - along * sight[0], pole[1] - along * sight[1], pole[2] - along * sight[2]))
    equator = _unit_vector(
        (
            sight[1] * north[2] - sight[2] * north[1],
            sight[2] * north[0] - sight[0] * north[2],
            sight[0] * north[1] - sight[1] * north[0],
        )
    )
    # Orient the equator axis towards celestial east (increasing right ascension).
    ra = math.atan2(sight[1], sight[0])
    if _dot(equator, (-math.sin(ra), math.cos(ra), 0.0)) < 0.0:
        equator = (-equator[0], -equator[1], -equator[2])
    positions = []
    for name, _radius in MOONS:
        moon = moons[name]
        positions.append(
            {
                'moon': name,
                'x': _dot(moon, equator) / _JUPITER_RADIUS_AU,
                'y': _dot(moon, north) / _JUPITER_RADIUS_AU,
                'in_front': _dot(moon, sight) < 0.0,
            }
        )
    return positions


def _refine(start: Time, end: Time, moon: str, phenomenon: str, state_at_start: bool) -> Time:
    """Bisect the instant between ``start`` and ``end`` where ``phenomenon`` changes state."""
    low, high = start, end
    while high.ut - low.ut > _SEARCH_PRECISION_DAYS:
        middle = low.AddDays((high.ut - low.ut) / 2.0)
        if phenomena_states(middle)[moon][phenomenon] == state_at_start:
            low = middle
        else:
            high = middle
    return low.AddDays((high.ut - low.ut) / 2.0)


def find_phenomena(start: Time, end: Time) -> list[dict[str, Any]]:
    """Every phenomenon in progress between ``start`` and ``end``, sorted by start time.

    Entries: ``{moon, type, start, end}`` (Astronomy Engine times). A phenomenon already in
    progress at ``start`` (or still at ``end``) has ``start`` (or ``end``) set to ``None``.
    """
    events: list[dict[str, Any]] = []
    open_events: dict[tuple[str, str], dict[str, Any]] = {}
    previous_time = start
    previous = phenomena_states(start)
    for name, _radius in MOONS:
        for phenomenon in PHENOMENA:
            if previous[name][phenomenon]:
                open_events[(name, phenomenon)] = {'moon': name, 'type': phenomenon, 'start': None, 'end': None}
    steps = max(1, math.ceil((end.ut - start.ut) / _SEARCH_STEP_DAYS))
    for index in range(1, steps + 1):
        current_time = start.AddDays(min(index * _SEARCH_STEP_DAYS, end.ut - start.ut))
        current = phenomena_states(current_time)
        for name, _radius in MOONS:
            for phenomenon in PHENOMENA:
                was, now = previous[name][phenomenon], current[name][phenomenon]
                if was == now:
                    continue
                instant = _refine(previous_time, current_time, name, phenomenon, was)
                if now:
                    open_events[(name, phenomenon)] = {'moon': name, 'type': phenomenon, 'start': instant, 'end': None}
                else:
                    event = open_events.pop((name, phenomenon), None)
                    if event is not None:
                        event['end'] = instant
                        events.append(event)
        previous, previous_time = current, current_time
    events.extend(open_events.values())
    events.sort(key=lambda event: event['start'].ut if event['start'] is not None else start.ut)
    return events
