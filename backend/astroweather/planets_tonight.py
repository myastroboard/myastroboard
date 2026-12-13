"""The planets tonight, for one location: when each is up, how high it gets and what it looks like.

For every planet from Mercury to Neptune:

- the observing night is the time the Sun's centre spends below -6 deg geometric altitude (civil dusk
  to civil dawn): planets
  are bright enough to be observed in nautical twilight, Mercury and Venus often only then;
- its altitude through that night (10-minute steps, with standard refraction), the highest point
  (``best_time``), and the part of the night it spends above 10 deg (``visible_from`` / ``_to``);
- its rise, transit and set nearest to that night;
- its physical ephemeris at the best time (``astroweather.planet_physical``: magnitude, phase,
  apparent diameter, Saturn's ring tilt) and its elongation from the Sun.

Jupiter also gets the positions of its Galilean moons at its best time and the moon phenomena
of the night (``astroweather.jupiter_moons``).

Times are ISO 8601 UTC strings; the route adds the location's timezone.
"""

import math
from datetime import UTC, datetime
from typing import Any

from astronomy import (
    KM_PER_AU,
    Body,
    Direction,
    Elongation,
    Equator,
    Horizon,
    Observer,
    Refraction,
    SearchAltitude,
    SearchHourAngle,
    SearchRiseSet,
    Time,
    Visibility,
)

from astroweather import jupiter_moons
from astroweather.planet_physical import PLANETS, physical_ephemeris

# The Sun below this altitude makes the observing night (civil dusk to civil dawn).
NIGHT_SUN_ALTITUDE_DEG = -6.0
# A planet is worth observing above this altitude.
MIN_USEFUL_ALTITUDE_DEG = 10.0
_SAMPLE_STEP_DAYS = 10.0 / 1440.0
# Longest window searched for dusk or dawn; a continuous night is capped at one day.
_SEARCH_LIMIT_DAYS = 1.5
_MAX_NIGHT_DAYS = 1.0


def _astro_time(value: datetime) -> Time:
    """Naive UTC datetime -> Astronomy Engine time."""
    return Time.Make(
        value.year, value.month, value.day, value.hour, value.minute, value.second + value.microsecond / 1e6
    )


def _iso(value: Time | None) -> str | None:
    """ISO 8601 UTC string (seconds precision) of an Astronomy Engine time."""
    if value is None:
        return None
    return value.Utc().replace(microsecond=0).isoformat() + 'Z'


def altitude(body: Body, observer: Observer, t: Time, refraction: Refraction = Refraction.Normal) -> float:
    """Altitude (deg) of ``body`` at ``t``: apparent (standard refraction) unless told otherwise."""
    equ = Equator(body, t, observer, True, True)
    return Horizon(t, observer, equ.ra, equ.dec, refraction).altitude


def night_window(observer: Observer, now: Time) -> tuple[Time, Time] | None:
    """Start and end of the observing night that contains ``now``, or of the next one.

    ``None`` when the Sun stays above -6 deg (midnight sun). In a polar night the window starts at
    ``now`` and lasts one day.
    """
    # Twilight is defined on the Sun's geometric altitude, as SearchAltitude uses it.
    if altitude(Body.Sun, observer, now, Refraction.Airless) < NIGHT_SUN_ALTITUDE_DEG:
        start = now
        search = now.AddDays(-_SEARCH_LIMIT_DAYS)
        while True:
            dusk = SearchAltitude(Body.Sun, observer, Direction.Set, search, _SEARCH_LIMIT_DAYS, NIGHT_SUN_ALTITUDE_DEG)
            if dusk is None or dusk.ut > now.ut:
                break
            start = dusk
            search = dusk.AddDays(1e-3)
    else:
        dusk = SearchAltitude(Body.Sun, observer, Direction.Set, now, _SEARCH_LIMIT_DAYS, NIGHT_SUN_ALTITUDE_DEG)
        if dusk is None:
            return None
        start = dusk
    dawn = SearchAltitude(Body.Sun, observer, Direction.Rise, start, _SEARCH_LIMIT_DAYS, NIGHT_SUN_ALTITUDE_DEG)
    end = dawn if dawn is not None else start.AddDays(_MAX_NIGHT_DAYS)
    if end.ut - start.ut > _MAX_NIGHT_DAYS:
        end = start.AddDays(_MAX_NIGHT_DAYS)
    return start, end


# IAU mean radius of the Moon, the one JPL Horizons uses for its apparent diameter.
MOON_RADIUS_KM = 1737.4


def moon_diameter_arcsec(observer: Observer, t: Time) -> float:
    """Apparent (topocentric) diameter of the Moon seen by ``observer`` at ``t``."""
    distance_km = Equator(Body.Moon, t, observer, True, True).dist * KM_PER_AU
    return math.degrees(2.0 * math.asin(MOON_RADIUS_KM / distance_km)) * 3600.0


def _samples(start: Time, end: Time) -> list[Time]:
    count = max(1, math.ceil((end.ut - start.ut) / _SAMPLE_STEP_DAYS))
    return [start.AddDays(min(i * _SAMPLE_STEP_DAYS, end.ut - start.ut)) for i in range(count + 1)]


def rise_transit_set(
    body: Body, observer: Observer, anchor: Time, height_above_horizon_m: float = 0.0
) -> dict[str, str | None]:
    """Rise, transit and set in the day centred on ``anchor`` (``None`` for an event that does not occur).

    Rise and set are for the centre of the planet at an apparent altitude of 0 deg over a flat
    horizon, the almanac convention: a location's elevation is above sea level, not above the land
    around it. ``height_above_horizon_m`` lowers the horizon by the dip seen from that height.
    """
    search = anchor.AddDays(-0.5)
    rise = SearchRiseSet(body, observer, Direction.Rise, search, 1.0, height_above_horizon_m)
    set_ = SearchRiseSet(body, observer, Direction.Set, search, 1.0, height_above_horizon_m)
    transit = SearchHourAngle(body, observer, 0.0, search, +1)
    transit_time = transit.time if transit.time.ut - search.ut <= 1.0 else None
    return {'rise': _iso(rise), 'transit': _iso(transit_time), 'set': _iso(set_)}


def _night_track(body: Body, observer: Observer, samples: list[Time]) -> dict[str, Any]:
    """Highest point of ``body`` during the night and the part spent above the useful altitude."""
    altitudes = [altitude(body, observer, t) for t in samples]
    best = max(range(len(samples)), key=lambda i: altitudes[i])
    useful = [i for i, value in enumerate(altitudes) if value >= MIN_USEFUL_ALTITUDE_DEG]
    return {
        'best_time': samples[best],
        'max_altitude_deg': altitudes[best],
        'visible': bool(useful),
        'visible_from': samples[useful[0]] if useful else None,
        'visible_to': samples[useful[-1]] if useful else None,
    }


def _jupiter_section(observer: Observer, at: Time, window: tuple[Time, Time] | None) -> dict[str, Any]:
    """Galilean moon positions at ``at`` and the moon phenomena of the night."""
    positions = [
        {**entry, 'x': round(entry['x'], 2), 'y': round(entry['y'], 2)} for entry in jupiter_moons.moon_positions(at)
    ]
    events = []
    if window is not None:
        start, end = window
        for event in jupiter_moons.find_phenomena(start, end):
            first = event['start'] if event['start'] is not None else start
            last = event['end'] if event['end'] is not None else end
            middle = first.AddDays((last.ut - first.ut) / 2.0)
            heights = [altitude(Body.Jupiter, observer, t) for t in (first, middle, last)]
            events.append(
                {
                    'moon': event['moon'],
                    'type': event['type'],
                    'start': _iso(event['start']),
                    'end': _iso(event['end']),
                    'jupiter_altitude_start_deg': round(heights[0], 1),
                    'jupiter_altitude_end_deg': round(heights[2], 1),
                    'visible': max(heights) >= MIN_USEFUL_ALTITUDE_DEG,
                }
            )
    return {'moons_time': _iso(at), 'moons': positions, 'events': events}


def build_planets_tonight(
    latitude: float, longitude: float, elevation: float = 0.0, now: datetime | None = None
) -> dict[str, Any]:
    """Visibility and physical ephemeris of every planet for the observing night.

    ``now`` is a naive UTC datetime (defaults to the current time).
    """
    observer = Observer(latitude, longitude, elevation)
    reference = _astro_time(now if now is not None else datetime.now(UTC).replace(tzinfo=None))
    window = night_window(observer, reference)
    samples = _samples(*window) if window is not None else []
    anchor = window[0].AddDays((window[1].ut - window[0].ut) / 2.0) if window is not None else reference

    planets: list[dict[str, Any]] = []
    jupiter: dict[str, Any] | None = None
    for name, model in PLANETS.items():
        track = _night_track(model.body, observer, samples) if samples else None
        at = track['best_time'] if track is not None else reference
        physical = physical_ephemeris(name, at)
        elongation = Elongation(model.body, at)
        entry: dict[str, Any] = {
            'id': name,
            'magnitude': round(physical['magnitude'], 2),
            'illuminated_percent': round(physical['illuminated_percent'], 1),
            'diameter_arcsec': round(physical['diameter_arcsec'], 2),
            'distance_au': round(physical['distance_au'], 3),
            # Sidereal rotation period from the IAU rotation rate (negative: retrograde rotation).
            'rotation_period_h': round(360.0 / model.prime_meridian[1] * 24.0, 4),
            'sub_earth_lat_deg': round(physical['sub_earth_lat_deg'], 2),
            'elongation_deg': round(elongation.elongation, 1),
            'elongation_side': 'morning' if elongation.visibility == Visibility.Morning else 'evening',
            **rise_transit_set(model.body, observer, anchor),
            'best_time': _iso(track['best_time']) if track else None,
            'max_altitude_deg': round(track['max_altitude_deg'], 1) if track else None,
            'visible': track['visible'] if track else False,
            'visible_from': _iso(track['visible_from']) if track else None,
            'visible_to': _iso(track['visible_to']) if track else None,
        }
        if name == 'saturn':
            tilt = physical['ring_tilt_deg']
            entry['ring_tilt_deg'] = round(abs(tilt), 1)
            entry['ring_face'] = 'north' if tilt >= 0.0 else 'south'
        if name == 'jupiter':
            jupiter = _jupiter_section(observer, at, window)
        planets.append(entry)

    return {
        'time': _iso(reference),
        'night': {'start': _iso(window[0]), 'end': _iso(window[1])} if window is not None else None,
        'planets': planets,
        'jupiter': jupiter,
        # For the Moon mosaic of the planetary imaging calculator: at the reference instant.
        'moon_diameter_arcsec': round(moon_diameter_arcsec(observer, reference), 1),
    }
