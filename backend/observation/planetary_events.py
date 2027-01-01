"""
Planetary Events Service for MyAstroBoard

Calculates and provides information about planetary events:
- Conjunctions - two planets, a planet and a bright star, or the Moon and one of them close together in
  the sky, and lunar occultations - the Moon passing in front of one (astroweather.close_approaches)
- Planetary Oppositions - best visibility of outer planets (180° from Sun)
- Planetary Elongations - maximum angular distance from the Sun
- Retrograde Motion - apparent backward motion of planets

Conjunctions, oppositions and elongations are searched to the minute with Astronomy Engine, retrograde
motion day by day with Astropy.
All calculations account for observer location and timezone.
"""

from datetime import UTC, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import astronomy
import numpy as np
from astropy import units as u
from astropy.coordinates import (
    AltAz,
    EarthLocation,
    get_body,
)
from astropy.time import Time

from astroweather import close_approaches
from utils import parse_iso_to_utc
from utils.logging_config import get_logger

logger = get_logger(__name__)

# A planet stays within 10 deg of opposition for less than this on each side.
_OPPOSITION_REACH_DAYS = 20.0

# Mercury, Venus, Mars, Jupiter, Saturn, Uranus, Neptune
PLANETS = {
    'Mercury': {'min_elong': 18, 'has_opposition': False},
    'Venus': {'min_elong': 46, 'has_opposition': False},
    'Mars': {'min_elong': 0, 'has_opposition': True},
    'Jupiter': {'min_elong': 0, 'has_opposition': True},
    'Saturn': {'min_elong': 0, 'has_opposition': True},
    'Uranus': {'min_elong': 0, 'has_opposition': True},
    'Neptune': {'min_elong': 0, 'has_opposition': True},
}


class PlanetaryEventsService:
    """
    Calculates planetary events for a given location.
    Provides conjunction, opposition, elongation, and retrograde motion data.
    """

    def __init__(self, latitude: float, longitude: float, elevation: float = 0, timezone: str = "UTC"):
        """
        Initialize planetary events service.

        Args:
            latitude: Observer latitude in degrees
            longitude: Observer longitude in degrees
            elevation: Observer elevation in meters (default 0)
            timezone: IANA timezone string (default UTC)
        """
        self.latitude = latitude
        self.longitude = longitude
        self.elevation = elevation
        self.timezone = ZoneInfo(timezone)
        self.location = EarthLocation(lat=latitude * u.deg, lon=longitude * u.deg, height=elevation * u.m)

    def get_planetary_events(self, days_ahead: int = 365) -> list[dict[str, Any]]:
        """
        Get all planetary events for the next N days.

        Args:
            days_ahead: Number of days to calculate ahead (default 365)

        Returns:
            List of planetary events, sorted by date
        """
        events = []
        now_utc = datetime.now(tz=ZoneInfo("UTC"))
        start_date = Time(now_utc)
        end_date = Time(now_utc + timedelta(days=days_ahead))

        now = astronomy.Time.Make(
            now_utc.year, now_utc.month, now_utc.day, now_utc.hour, now_utc.minute, now_utc.second
        )

        # Pre-compute all planet + sun positions in 8 vectorized calls.
        # This replaces ~21,000 individual Astropy calls with 8 array calls.
        self._prefetch_coords(start_date, days_ahead)

        try:
            events.extend(self._find_close_approaches(now, days_ahead))
            events.extend(self._find_oppositions(start_date, end_date))
            events.extend(self._find_elongations(now, days_ahead))
            events.extend(self._find_retrograde_periods(start_date, end_date))
        except Exception as e:
            logger.error(f"Error calculating planetary events: {e}")
            return []

        # Sort by absolute instant (parsed from the local ISO strings) so events
        # stay correctly ordered across a daylight-saving offset change.
        events.sort(key=lambda x: parse_iso_to_utc(x.get('peak_time') or x.get('start_time')))
        return events

    def _prefetch_coords(self, start_date: Time, days_ahead: int, step_days: float = 1.0) -> None:
        """Pre-compute all planet + sun SkyCoord arrays in vectorized Astropy calls.
        Results stored as self._t_arr and self._coords for use by the _find_* methods.
        """
        n = int(days_ahead / step_days) + 1
        t_arr = start_date + np.arange(n) * step_days * u.day
        self._t_arr = t_arr
        self._step_days = step_days
        self._coords: dict[str, Any] = {}
        for body in list(PLANETS.keys()) + ['sun']:
            self._coords[body] = get_body(body, t_arr, self.location)

    @staticmethod
    def _find_runs(boolean_arr: np.ndarray):
        """Return (start, end) index pairs for all contiguous True runs (end is exclusive)."""
        padded = np.concatenate([[False], boolean_arr, [False]])
        transitions = np.diff(padded.astype(int))
        starts = np.where(transitions == 1)[0]
        ends = np.where(transitions == -1)[0]
        return list(zip(starts, ends, strict=False))

    def _find_close_approaches(self, start: astronomy.Time, days_ahead: int) -> list[dict[str, Any]]:
        """Conjunctions of the Moon, the planets and bright stars, and lunar occultations."""
        observer = astronomy.Observer(self.latitude, self.longitude, self.elevation)
        return [
            self._occultation_event(approach) if approach['occultation'] else self._conjunction_event(approach)
            for approach in close_approaches.find_approaches(observer, start, float(days_ahead))
        ]

    def _conjunction_event(self, approach: dict[str, Any]) -> dict[str, Any]:
        """Two objects close together: the closest moment, and when to look at them from here."""
        first, second = approach['a'].name, approach['b'].name
        gap = approach['separation_deg']
        view = approach['view']
        with_moon = first == 'Moon'
        remarkable = close_approaches.is_remarkable(approach)
        importance = 'low'
        if remarkable:
            importance = 'high'
        elif view and approach['a'].naked_eye and approach['b'].naked_eye:
            importance = 'medium' if view['separation_deg'] < (3.0 if with_moon else 2.0) else 'low'
        last = view['time'] if view and view['time'].ut > approach['to'].ut else approach['to']
        return {
            'event_type': 'Moon Conjunction' if with_moon else 'Planetary Conjunction',
            'title': f'{first} - {second} Conjunction',
            'description': (
                f'The Moon passes within {gap:.2f}° of {second}'
                if with_moon
                else f'{first} and {second} are {gap:.2f}° apart at their closest'
            ),
            'peak_time': self._local_iso(approach['time']),
            'start_time': self._local_iso(approach['from']),
            'end_time': self._local_iso(last),
            'min_separation_degrees': gap,
            'visibility': view is not None,
            'importance': importance,
            'remarkable': remarkable,
            'best_time': self._local_iso(view['time']) if view else None,
            'best_separation_degrees': round(view['separation_deg'], 3) if view else None,
            'best_altitude_degrees': round(view['altitude_deg'], 1) if view else None,
            'raw_data': {'planet1': first, 'planet2': second, 'separation_degrees': gap},
        }

    def _occultation_event(self, approach: dict[str, Any]) -> dict[str, Any]:
        """The Moon hiding a planet or a star: dated by the first contact that can be seen from here."""
        name = approach['b'].name
        hidden = approach['occultation']
        contacts = {
            key: {
                'time': self._local_iso(hidden[key]['time']),
                'altitude_degrees': round(hidden[key]['altitude_deg'], 1),
                'visible': hidden[key]['visible'],
                'limb': hidden[key]['limb'],
            }
            for key in ('disappearance', 'reappearance')
        }
        first_seen = 'disappearance' if contacts['disappearance']['visible'] else 'reappearance'
        remarkable = close_approaches.is_remarkable(approach)
        return {
            'event_type': 'Lunar Occultation',
            'title': f'Lunar Occultation: {name}',
            'description': f'The Moon passes in front of {name}',
            'peak_time': contacts[first_seen]['time'],
            'start_time': contacts['disappearance']['time'],
            'end_time': contacts['reappearance']['time'],
            'min_separation_degrees': approach['separation_deg'],
            'visibility': True,
            'importance': 'high' if remarkable else 'medium',
            'remarkable': remarkable,
            'contacts': contacts,
            'grazing': hidden['grazing'],
            'raw_data': {
                'planet1': 'Moon',
                'planet2': name,
                'separation_degrees': approach['separation_deg'],
                'grazing': hidden['grazing'],
            },
        }

    def _find_oppositions(self, start_date: Time, end_date: Time) -> list[dict[str, Any]]:
        """Find oppositions using pre-computed vectorized positions."""
        coords = getattr(self, '_coords', None)
        t_arr = getattr(self, '_t_arr', None)
        if coords is None or t_arr is None:
            return []

        events = []
        n = len(t_arr)
        outer_planets = ['Mars', 'Jupiter', 'Saturn', 'Uranus', 'Neptune']

        for planet in outer_planets:
            try:
                seps = np.asarray(coords[planet].separation(coords['sun']).degree)
                in_opposition = (seps >= 170) & (seps <= 190)
                for s, e in self._find_runs(in_opposition):
                    # Searched from before the window: today it may already be behind us
                    first_day = t_arr[s].to_datetime()
                    opposition = astronomy.SearchRelativeLongitude(
                        getattr(astronomy.Body, planet),
                        0.0,
                        astronomy.Time.Make(first_day.year, first_day.month, first_day.day, 0, 0, 0).AddDays(
                            -_OPPOSITION_REACH_DAYS
                        ),
                    )
                    events.append(
                        {
                            'event_type': 'Planetary Opposition',
                            'title': f'{planet} at Opposition',
                            'description': f'{planet} is at opposition (best visibility). Optimal for observation.',
                            'peak_time': self._local_iso(opposition),
                            'start_time': self._to_local_iso(t_arr[s]),
                            'end_time': self._to_local_iso(t_arr[min(e, n - 1)]),
                            'elongation_degrees': 180.0,
                            'visibility': True,
                            'importance': 'high',
                            'raw_data': {
                                'planet': planet,
                                'elongation': 180.0,
                                'best_viewing_time': self._local_iso(opposition),
                            },
                        }
                    )
            except Exception as ex:
                logger.debug(f"Error finding opposition for {planet}: {ex}")

        return events

    def _find_elongations(self, start: astronomy.Time, days_ahead: int) -> list[dict[str, Any]]:
        """Find the maximum elongations of Mercury and Venus."""
        events = []
        for planet in ('Mercury', 'Venus'):
            try:
                found = astronomy.SearchMaxElongation(getattr(astronomy.Body, planet), start)
                while found is not None and found.time.ut <= start.ut + days_ahead:
                    if found.elongation >= PLANETS[planet]['min_elong']:
                        peak_time = self._local_iso(found.time)
                        events.append(
                            {
                                'event_type': 'Planetary Elongation',
                                'title': f'{planet} at Maximum Elongation',
                                'description': (
                                    f'{planet} reaches maximum elongation ({found.elongation:.1f}°). Best viewing time.'
                                ),
                                'peak_time': peak_time,
                                'elongation_degrees': found.elongation,
                                'visibility': True,
                                'importance': 'medium',
                                'raw_data': {
                                    'planet': planet,
                                    'elongation': found.elongation,
                                    'occurs_at': peak_time,
                                },
                            }
                        )
                    found = astronomy.SearchMaxElongation(getattr(astronomy.Body, planet), found.time.AddDays(1.0))
            except Exception as ex:
                logger.debug(f"Error finding elongation for {planet}: {ex}")

        return events

    def _find_retrograde_periods(self, start_date: Time, end_date: Time) -> list[dict[str, Any]]:
        """Find retrograde motion using pre-computed vectorized RA arrays."""
        coords = getattr(self, '_coords', None)
        t_arr = getattr(self, '_t_arr', None)
        if coords is None or t_arr is None:
            return []

        events = []
        n = len(t_arr)

        for planet in list(PLANETS.keys()):
            try:
                ra = np.asarray(coords[planet].ra.degree)
                dra = np.diff(ra)
                dra[dra > 180] -= 360
                dra[dra < -180] += 360
                is_retrograde = dra < -0.05
                for s, e in self._find_runs(is_retrograde):
                    duration_days = float(e - s)  # 1-day steps
                    start_time = t_arr[s]
                    end_time = t_arr[min(e, n - 1)]
                    events.append(
                        {
                            'event_type': 'Planetary Retrograde',
                            'title': f'{planet} Retrograde Motion',
                            'description': f'{planet} appears to move backward for ~{duration_days:.0f} days.',
                            'start_time': self._to_local_iso(start_time),
                            'end_time': self._to_local_iso(end_time),
                            'duration_days': duration_days,
                            'visibility': self._is_planet_visible(planet, start_time),
                            'importance': 'medium',
                            'raw_data': {
                                'planet': planet,
                                'duration_days': duration_days,
                            },
                        }
                    )
            except Exception as ex:
                logger.debug(f"Error finding retrograde for {planet}: {ex}")

        return events

    def _angular_separation(self, planet1: str, planet2: str, time: Time) -> float:
        """Calculate angular separation between two planets in degrees."""
        try:
            p1 = get_body(planet1, time, self.location)
            p2 = get_body(planet2, time, self.location)

            sep = p1.separation(p2)
            # Handle both scalar and array returns from Astropy
            sep_val = sep.degree
            if isinstance(sep_val, np.ndarray):
                return float(np.real(sep_val.flat[0]))
            elif isinstance(sep_val, complex):
                return float(np.real(sep_val))
            else:
                return float(np.real(sep_val))
        except Exception as e:
            logger.debug(f"Error calculating separation {planet1}-{planet2}: {e}")
            return float('inf')

    def _get_elongation(self, planet: str, time: Time) -> float:
        """Get angular distance from Sun to planet (elongation) in degrees."""
        try:
            planet_obj = get_body(planet, time, self.location)
            sun_obj = get_body('sun', time, self.location)

            elongation = planet_obj.separation(sun_obj)
            # Handle both scalar and array returns from Astropy
            elong_val = elongation.degree
            if isinstance(elong_val, np.ndarray):
                return float(np.real(elong_val.flat[0]))
            elif isinstance(elong_val, complex):
                return float(np.real(elong_val))
            else:
                return float(np.real(elong_val))
        except Exception as e:
            logger.debug(f"Error calculating elongation for {planet}: {e}")
            return 0.0

    def _is_planet_visible(self, planet: str, time: Time) -> bool:
        """Check if a planet is visible from the location."""
        try:
            planet_obj = get_body(planet, time, self.location)
            if planet_obj is None:
                return False

            altaz = planet_obj.transform_to(AltAz(obstime=time, location=self.location))
            if altaz is None:
                return False

            # Planet is visible if above horizon and not too close to Sun
            sun_obj = get_body('sun', time, self.location)
            if sun_obj is None:
                return False

            # Handle both scalar and array returns
            elong_val = planet_obj.separation(sun_obj).degree
            if isinstance(elong_val, np.ndarray):
                elongation = float(np.real(elong_val.flat[0]))
            elif isinstance(elong_val, complex):
                elongation = float(np.real(elong_val))
            else:
                elongation = float(np.real(elong_val))

            # astropy SkyCoord attributes are untyped (inferred as SkyCoord | Any | None)
            alt_val = altaz.alt.degree  # pyright: ignore[reportOptionalMemberAccess]
            if isinstance(alt_val, np.ndarray):
                altitude = float(np.real(alt_val.flat[0]))
            elif isinstance(alt_val, complex):
                altitude = float(np.real(alt_val))
            else:
                # astropy SkyCoord attributes are untyped (inferred as SkyCoord | Any | None)
                altitude = float(np.real(alt_val))  # pyright: ignore[reportArgumentType, reportCallIssue]

            return altitude > 5 and elongation > 10
        except Exception:
            return False

    def _local_iso(self, time: astronomy.Time) -> str:
        """An Astronomy Engine time as an ISO string in the location's timezone, to the second."""
        return time.Utc().replace(microsecond=0, tzinfo=UTC).astimezone(self.timezone).isoformat()

    def _to_local_iso(self, time: Time) -> str:
        """Convert Astropy Time to configured local timezone ISO string with offset."""
        dt = time.to_datetime(timezone=self.timezone)
        return dt.isoformat() if isinstance(dt, datetime) else str(dt)
