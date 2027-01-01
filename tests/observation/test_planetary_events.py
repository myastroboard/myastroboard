"""
Tests for planetary_events.py (PlanetaryEventsService).
Covers the events built from the close approaches, oppositions, elongations, retrograde motion and helpers.
"""

from datetime import datetime, timedelta
from unittest.mock import patch

import astronomy
import numpy as np
import pytest

from observation.planetary_events import PLANETS, PlanetaryEventsService


class TestPlanetaryEventsConstants:
    """Tests for module-level constants."""

    def test_planets_dict_contains_seven_planets(self):
        assert len(PLANETS) == 7

    def test_outer_planets_have_opposition(self):
        outer = ["Mars", "Jupiter", "Saturn", "Uranus", "Neptune"]
        for planet in outer:
            assert PLANETS[planet]["has_opposition"] is True

    def test_inner_planets_have_no_opposition(self):
        for planet in ["Mercury", "Venus"]:
            assert PLANETS[planet]["has_opposition"] is False


class TestPlanetaryEventsInit:
    """Tests for PlanetaryEventsService initialization."""

    def test_basic_init(self):
        svc = PlanetaryEventsService(45.0, -73.5, 50, "America/Montreal")
        assert svc.latitude == 45.0
        assert svc.longitude == -73.5

    def test_location_object_created(self):
        svc = PlanetaryEventsService(0.0, 0.0)
        assert svc.location is not None


class TestFindRuns:
    """Tests for the static _find_runs helper."""

    def test_single_run(self):
        arr = np.array([False, True, True, True, False])
        runs = PlanetaryEventsService._find_runs(arr)
        assert len(runs) == 1
        start, end = runs[0]
        assert start == 1
        assert end == 4

    def test_multiple_runs(self):
        arr = np.array([True, True, False, True, False])
        runs = PlanetaryEventsService._find_runs(arr)
        assert len(runs) == 2

    def test_no_runs(self):
        arr = np.array([False, False, False])
        runs = PlanetaryEventsService._find_runs(arr)
        assert len(runs) == 0

    def test_all_true(self):
        arr = np.array([True, True, True])
        runs = PlanetaryEventsService._find_runs(arr)
        assert len(runs) == 1

    def test_single_element_true(self):
        arr = np.array([True])
        runs = PlanetaryEventsService._find_runs(arr)
        assert len(runs) == 1


class TestToLocalIso:
    """Tests for _to_local_iso formatting."""

    def test_returns_string(self):
        from astropy.time import Time

        svc = PlanetaryEventsService(45.0, -73.5, timezone="America/Montreal")
        t = Time("2026-06-21T12:00:00", format="isot", scale="utc")
        result = svc._to_local_iso(t)
        assert isinstance(result, str)


class TestPrefetchCoords:
    """Tests for _prefetch_coords vectorized caching."""

    def test_prefetch_stores_t_arr(self):
        from datetime import datetime
        from zoneinfo import ZoneInfo

        from astropy.time import Time

        svc = PlanetaryEventsService(45.0, -73.5)
        now = Time(datetime(2026, 6, 1, 0, 0, tzinfo=ZoneInfo("UTC")))
        svc._prefetch_coords(now, 10)
        assert hasattr(svc, "_t_arr")
        assert len(svc._t_arr) >= 1

    def test_prefetch_stores_all_planet_coords(self):
        from datetime import datetime
        from zoneinfo import ZoneInfo

        from astropy.time import Time

        svc = PlanetaryEventsService(45.0, -73.5)
        now = Time(datetime(2026, 6, 1, 0, 0, tzinfo=ZoneInfo("UTC")))
        svc._prefetch_coords(now, 5)
        for planet in list(PLANETS.keys()) + ["sun"]:
            assert planet in svc._coords


class TestOppositionsAndRetrograde:
    """Tests for _find_oppositions and the retrograde periods with real data."""

    def test_find_oppositions_returns_empty_without_prefetch(self):
        from datetime import datetime
        from zoneinfo import ZoneInfo

        from astropy.time import Time

        svc = PlanetaryEventsService(45.0, -73.5)
        now = Time(datetime(2026, 1, 1, 0, 0, tzinfo=ZoneInfo("UTC")))
        end = Time(datetime(2026, 6, 1, 0, 0, tzinfo=ZoneInfo("UTC")))
        events = svc._find_oppositions(now, end)
        assert events == []

    def test_find_retrograde_returns_empty_without_prefetch(self):
        from datetime import datetime
        from zoneinfo import ZoneInfo

        from astropy.time import Time

        svc = PlanetaryEventsService(45.0, -73.5)
        now = Time(datetime(2026, 1, 1, 0, 0, tzinfo=ZoneInfo("UTC")))
        end = Time(datetime(2026, 6, 1, 0, 0, tzinfo=ZoneInfo("UTC")))
        events = svc._find_retrograde_periods(now, end)
        assert events == []

    def test_get_planetary_events_returns_list(self):
        """Full integration test with real calculations over 30 days."""
        svc = PlanetaryEventsService(45.0, -73.5)
        events = svc.get_planetary_events(days_ahead=30)
        assert isinstance(events, list)

    def test_find_oppositions_returns_list_with_prefetch(self):
        from datetime import datetime
        from zoneinfo import ZoneInfo

        from astropy.time import Time

        svc = PlanetaryEventsService(45.0, -73.5)
        now = Time(datetime(2026, 1, 1, 0, 0, tzinfo=ZoneInfo("UTC")))
        end = Time(datetime(2026, 12, 31, 0, 0, tzinfo=ZoneInfo("UTC")))
        svc._prefetch_coords(now, 365)
        events = svc._find_oppositions(now, end)
        assert isinstance(events, list)

    def test_find_retrograde_returns_list_with_prefetch(self):
        from datetime import datetime
        from zoneinfo import ZoneInfo

        from astropy.time import Time

        svc = PlanetaryEventsService(45.0, -73.5)
        now = Time(datetime(2026, 1, 1, 0, 0, tzinfo=ZoneInfo("UTC")))
        end = Time(datetime(2026, 12, 31, 0, 0, tzinfo=ZoneInfo("UTC")))
        svc._prefetch_coords(now, 365)
        events = svc._find_retrograde_periods(now, end)
        assert isinstance(events, list)


class TestPlanetaryHelperMethods:
    """Tests for _angular_separation, _get_elongation, _is_planet_visible."""

    def setup_method(self):
        self.svc = PlanetaryEventsService(45.0, -73.5, timezone="America/Montreal")
        from astropy.time import Time

        self.t = Time("2026-06-21T02:00:00", format="isot", scale="utc")

    # --- _angular_separation ---
    def test_angular_separation_returns_float(self):
        result = self.svc._angular_separation("Jupiter", "Saturn", self.t)
        assert isinstance(result, float)

    def test_angular_separation_returns_inf_on_exception(self):
        from unittest.mock import patch

        with patch("observation.planetary_events.get_body", side_effect=Exception("fail")):
            result = self.svc._angular_separation("Jupiter", "Saturn", self.t)
        assert result == float('inf')

    # --- _get_elongation ---
    def test_get_elongation_returns_float(self):
        result = self.svc._get_elongation("Jupiter", self.t)
        assert isinstance(result, float)

    def test_get_elongation_returns_zero_on_exception(self):
        from unittest.mock import patch

        with patch("observation.planetary_events.get_body", side_effect=Exception("fail")):
            result = self.svc._get_elongation("Jupiter", self.t)
        assert result == 0.0

    # --- _is_planet_visible ---
    def test_is_planet_visible_returns_bool(self):
        result = self.svc._is_planet_visible("Jupiter", self.t)
        assert isinstance(result, bool)

    def test_is_planet_visible_returns_false_on_exception(self):
        from unittest.mock import patch

        with patch("observation.planetary_events.get_body", side_effect=Exception("fail")):
            result = self.svc._is_planet_visible("Jupiter", self.t)
        assert result is False

    def test_is_planet_visible_returns_false_when_none(self):
        from unittest.mock import patch

        with patch("observation.planetary_events.get_body", return_value=None):
            result = self.svc._is_planet_visible("Jupiter", self.t)
        assert result is False


class TestGetPlanetaryEventsExceptionPath:
    """Test get_planetary_events exception handling."""

    def test_returns_empty_list_on_exception(self):
        svc = PlanetaryEventsService(45.0, -73.5)
        from unittest.mock import patch

        with patch.object(svc, "_find_close_approaches", side_effect=Exception("boom")):
            result = svc.get_planetary_events(days_ahead=30)
        assert result == []


class TestPlanetaryFindMethodExceptionHandlers:
    """Cover per-planet exception handlers in _find_oppositions
    and _find_retrograde_periods."""

    def _make_svc_with_bad_coords(self):
        from datetime import datetime
        from unittest.mock import MagicMock
        from zoneinfo import ZoneInfo

        from astropy.time import Time

        svc = PlanetaryEventsService(45.0, -73.5)
        now = Time(datetime(2026, 1, 1, 0, 0, tzinfo=ZoneInfo("UTC")))
        end = Time(datetime(2026, 12, 31, 0, 0, tzinfo=ZoneInfo("UTC")))
        svc._prefetch_coords(now, 365)
        # Replace every coord with a mock that raises on separation/ra.degree
        bad = MagicMock()
        bad.separation.side_effect = Exception("boom")
        bad.ra.degree = MagicMock(side_effect=Exception("boom"))
        for body in list(svc._coords.keys()):
            svc._coords[body] = bad
        return svc, now, end

    def test_find_oppositions_exception_per_planet_swallowed(self):
        svc, now, end = self._make_svc_with_bad_coords()
        result = svc._find_oppositions(now, end)
        assert isinstance(result, list)

    def test_find_retrograde_exception_per_planet_swallowed(self):
        from datetime import datetime
        from zoneinfo import ZoneInfo

        from astropy.time import Time

        svc = PlanetaryEventsService(45.0, -73.5)
        now = Time(datetime(2026, 1, 1, 0, 0, tzinfo=ZoneInfo("UTC")))
        end = Time(datetime(2026, 12, 31, 0, 0, tzinfo=ZoneInfo("UTC")))
        svc._prefetch_coords(now, 365)

        class _BadRa:
            @property
            def degree(self):
                raise Exception("boom ra.degree")

        class _BadCoords:
            ra = _BadRa()

        for body in list(svc._coords.keys()):
            svc._coords[body] = _BadCoords()

        result = svc._find_retrograde_periods(now, end)
        assert isinstance(result, list)


class TestPlanetaryHelperArrayBranches:
    """Cover numpy-array and complex branches in helper methods."""

    def setup_method(self):
        self.svc = PlanetaryEventsService(45.0, -73.5, timezone="America/Montreal")
        from astropy.time import Time

        self.t = Time("2026-06-21T02:00:00", format="isot", scale="utc")

    def test_angular_separation_ndarray_branch(self):
        """sep.degree is ndarray."""
        from unittest.mock import MagicMock, patch

        fake_sep = MagicMock()
        fake_sep.degree = np.array([5.0])
        fake_body = MagicMock()
        fake_body.separation.return_value = fake_sep
        with patch("observation.planetary_events.get_body", return_value=fake_body):
            result = self.svc._angular_separation("Jupiter", "Saturn", self.t)
        assert isinstance(result, float)

    def test_angular_separation_complex_branch(self):
        """sep.degree is complex."""
        from unittest.mock import MagicMock, patch

        fake_sep = MagicMock()
        fake_sep.degree = complex(5.0, 0.0)
        fake_body = MagicMock()
        fake_body.separation.return_value = fake_sep
        with patch("observation.planetary_events.get_body", return_value=fake_body):
            result = self.svc._angular_separation("Jupiter", "Saturn", self.t)
        assert isinstance(result, float)

    def test_get_elongation_ndarray_branch(self):
        """elong_val is ndarray."""
        from unittest.mock import MagicMock, patch

        fake_elong = MagicMock()
        fake_elong.degree = np.array([45.0])
        fake_body = MagicMock()
        fake_body.separation.return_value = fake_elong
        with patch("observation.planetary_events.get_body", return_value=fake_body):
            result = self.svc._get_elongation("Jupiter", self.t)
        assert isinstance(result, float)

    def test_get_elongation_complex_branch(self):
        """elong_val is complex."""
        from unittest.mock import MagicMock, patch

        fake_elong = MagicMock()
        fake_elong.degree = complex(45.0, 0.0)
        fake_body = MagicMock()
        fake_body.separation.return_value = fake_elong
        with patch("observation.planetary_events.get_body", return_value=fake_body):
            result = self.svc._get_elongation("Jupiter", self.t)
        assert isinstance(result, float)

    def test_is_planet_visible_altaz_none_returns_false(self):
        """altaz is None."""
        from unittest.mock import MagicMock, patch

        fake_body = MagicMock()
        fake_body.transform_to.return_value = None
        with patch("observation.planetary_events.get_body", return_value=fake_body):
            result = self.svc._is_planet_visible("Jupiter", self.t)
        assert result is False

    def test_is_planet_visible_sun_obj_none_returns_false(self):
        """sun_obj is None."""
        from unittest.mock import MagicMock, patch

        fake_planet = MagicMock()
        fake_planet.transform_to.return_value = MagicMock()
        calls = [0]

        def get_body_side(name, *args, **kwargs):
            calls[0] += 1
            if name == 'sun':
                return None
            return fake_planet

        with patch("observation.planetary_events.get_body", side_effect=get_body_side):
            result = self.svc._is_planet_visible("Jupiter", self.t)
        assert result is False

    def test_is_planet_visible_elong_ndarray(self):
        """elong_val is ndarray."""
        from unittest.mock import MagicMock, patch

        fake_elong = MagicMock()
        fake_elong.degree = np.array([45.0])
        fake_altaz = MagicMock()
        fake_altaz.alt.degree = 30.0
        fake_planet = MagicMock()
        fake_planet.transform_to.return_value = fake_altaz
        fake_planet.separation.return_value = fake_elong
        fake_sun = MagicMock()

        def get_body_side(name, *args, **kwargs):
            return fake_sun if name == 'sun' else fake_planet

        with patch("observation.planetary_events.get_body", side_effect=get_body_side):
            result = self.svc._is_planet_visible("Jupiter", self.t)
        assert isinstance(result, bool)

    def test_is_planet_visible_elong_complex(self):
        """elong_val is complex."""
        from unittest.mock import MagicMock, patch

        fake_elong = MagicMock()
        fake_elong.degree = complex(45.0, 0.0)
        fake_altaz = MagicMock()
        fake_altaz.alt.degree = 30.0
        fake_planet = MagicMock()
        fake_planet.transform_to.return_value = fake_altaz
        fake_planet.separation.return_value = fake_elong
        fake_sun = MagicMock()

        def get_body_side(name, *args, **kwargs):
            return fake_sun if name == 'sun' else fake_planet

        with patch("observation.planetary_events.get_body", side_effect=get_body_side):
            result = self.svc._is_planet_visible("Jupiter", self.t)
        assert isinstance(result, bool)

    def test_is_planet_visible_alt_ndarray(self):
        """alt_val is ndarray."""
        from unittest.mock import MagicMock, patch

        fake_elong = MagicMock()
        fake_elong.degree = 45.0
        fake_altaz = MagicMock()
        fake_altaz.alt.degree = np.array([30.0])
        fake_planet = MagicMock()
        fake_planet.transform_to.return_value = fake_altaz
        fake_planet.separation.return_value = fake_elong
        fake_sun = MagicMock()

        def get_body_side(name, *args, **kwargs):
            return fake_sun if name == 'sun' else fake_planet

        with patch("observation.planetary_events.get_body", side_effect=get_body_side):
            result = self.svc._is_planet_visible("Jupiter", self.t)
        assert isinstance(result, bool)

    def test_is_planet_visible_alt_complex(self):
        """alt_val is complex."""
        from unittest.mock import MagicMock, patch

        fake_elong = MagicMock()
        fake_elong.degree = 45.0
        fake_altaz = MagicMock()
        fake_altaz.alt.degree = complex(30.0, 0.0)
        fake_planet = MagicMock()
        fake_planet.transform_to.return_value = fake_altaz
        fake_planet.separation.return_value = fake_elong
        fake_sun = MagicMock()

        def get_body_side(name, *args, **kwargs):
            return fake_sun if name == 'sun' else fake_planet

        with patch("observation.planetary_events.get_body", side_effect=get_body_side):
            result = self.svc._is_planet_visible("Jupiter", self.t)
        assert isinstance(result, bool)


@pytest.fixture(scope='module')
def paris_2027():
    """A year of conjunctions and occultations seen from Paris."""
    service = PlanetaryEventsService(48.85, 2.35, 50, 'Europe/Paris')
    return service._find_close_approaches(astronomy.Time.Make(2027, 1, 1, 12, 0, 0), 365)


def _event(events, title, month):
    found = [event for event in events if event['title'] == title and event['peak_time'][5:7] == month]
    assert len(found) == 1, [event['peak_time'] for event in found]
    return found[0]


class TestCloseApproachEvents:
    def test_a_conjunction_gives_its_closest_moment_and_when_to_look(self, paris_2027):
        """Venus and Mars are closest after midnight, below the horizon: seen at dusk, the evening before."""
        event = _event(paris_2027, 'Venus - Mars Conjunction', '11')
        assert event['event_type'] == 'Planetary Conjunction'
        assert event['peak_time'][:16] in ('2027-11-25T01:40', '2027-11-25T01:41', '2027-11-25T01:42')
        assert event['min_separation_degrees'] == pytest.approx(0.310, abs=0.004)
        assert event['best_time'].startswith('2027-11-24T17:')
        assert event['best_separation_degrees'] == pytest.approx(0.35, abs=0.02)
        assert event['best_altitude_degrees'] >= 5.0
        assert (event['visibility'], event['remarkable'], event['importance']) == (True, True, 'high')
        assert event['raw_data']['planet1'] == 'Venus' and event['raw_data']['planet2'] == 'Mars'

    def test_a_conjunction_in_the_glare_of_the_sun_is_not_visible(self, paris_2027):
        """Venus and Jupiter at 0.5 deg in August 2027, but 4 deg from the Sun."""
        event = _event(paris_2027, 'Venus - Jupiter Conjunction', '08')
        assert event['min_separation_degrees'] == pytest.approx(0.494, abs=0.004)
        assert (event['visibility'], event['remarkable'], event['importance']) == (False, False, 'low')
        assert event['best_time'] is None and event['best_altitude_degrees'] is None

    def test_a_wide_pass_of_the_moon_is_no_occasion(self, paris_2027):
        event = _event(paris_2027, 'Moon - Jupiter Conjunction', '01')
        assert event['event_type'] == 'Moon Conjunction'
        assert (event['visibility'], event['remarkable'], event['importance']) == (True, False, 'medium')
        assert event['start_time'] < event['peak_time'] < event['end_time']

    def test_an_occultation_is_dated_by_its_first_visible_contact(self, paris_2027):
        """Alcyone on 24 August: both contacts are seen, behind the lit edge first as the Moon wanes."""
        event = _event(paris_2027, 'Lunar Occultation: Alcyone', '08')
        contacts = event['contacts']
        assert event['event_type'] == 'Lunar Occultation'
        assert event['peak_time'] == event['start_time'] == contacts['disappearance']['time']
        assert event['end_time'] == contacts['reappearance']['time']
        assert event['peak_time'].startswith('2027-08-25T00:53') and event['peak_time'].endswith('+02:00')
        assert (contacts['disappearance']['limb'], contacts['reappearance']['limb']) == ('lit', 'dark')
        assert contacts['disappearance']['visible'] and contacts['reappearance']['visible']
        # A third-magnitude star is for a telescope: worth a line, not a notification
        assert (event['remarkable'], event['importance'], event['grazing']) == (False, 'medium', False)

    def test_an_occultation_seen_only_at_its_end_is_dated_by_its_end(self, paris_2027):
        """Nunki, 24 May: hidden below the horizon, back 7 deg high."""
        event = _event(paris_2027, 'Lunar Occultation: Nunki', '05')
        assert not event['contacts']['disappearance']['visible']
        assert event['peak_time'] == event['contacts']['reappearance']['time'] == event['end_time']

    def test_an_occulted_pair_is_not_listed_twice(self, paris_2027):
        moon = [event for event in paris_2027 if event['raw_data']['planet1'] == 'Moon']
        days = [(event['raw_data']['planet2'], event['peak_time'][:10]) for event in moon]
        assert len(days) == len(set(days))

    def test_the_end_reaches_the_best_time(self, paris_2027):
        """An evening that comes after the pair has left its limit still counts."""
        for event in paris_2027:
            if event.get('best_time'):
                assert datetime.fromisoformat(event['best_time']) <= datetime.fromisoformat(event['end_time'])


class TestExactDates:
    """Oppositions and elongations against the published dates of 2027."""

    @staticmethod
    def _service_on(day):
        from astropy.time import Time

        service = PlanetaryEventsService(45.0, 5.0)
        start = Time(day)
        service._prefetch_coords(start, 365)
        return service._find_oppositions(start, start)

    def test_oppositions_fall_at_their_exact_time(self):
        found = {event['raw_data']['planet']: event['peak_time'][:13] for event in self._service_on('2027-01-01')}
        assert found == {
            'Mars': '2027-02-19T15',
            'Jupiter': '2027-02-11T00',
            'Saturn': '2027-10-18T00',
            'Uranus': '2027-11-30T09',
            'Neptune': '2027-09-28T14',
        }

    def test_an_opposition_already_past_keeps_its_date(self):
        """Five days later Jupiter is still listed, with the day it happened and not today's."""
        jupiter = [event for event in self._service_on('2027-02-16') if event['raw_data']['planet'] == 'Jupiter']
        assert [event['peak_time'][:10] for event in jupiter] == ['2027-02-11']

    def test_elongations_fall_at_their_exact_time(self):
        events = PlanetaryEventsService(45.0, 5.0)._find_elongations(astronomy.Time.Make(2027, 1, 1, 0, 0, 0), 90)
        found = [
            (event['raw_data']['planet'], event['peak_time'][:10], round(event['elongation_degrees'], 1))
            for event in events
        ]
        assert found == [
            ('Mercury', '2027-02-03', 18.3),
            ('Mercury', '2027-03-17', 27.6),
            ('Venus', '2027-01-03', 47.0),
        ]

    def test_a_planet_that_fails_does_not_hide_the_other(self):
        search = astronomy.SearchMaxElongation

        def failing(body, start):
            if body == astronomy.Body.Mercury:
                raise ValueError('no convergence')
            return search(body, start)

        with patch('observation.planetary_events.astronomy.SearchMaxElongation', failing):
            events = PlanetaryEventsService(45.0, 5.0)._find_elongations(astronomy.Time.Make(2027, 1, 1, 0, 0, 0), 30)
        assert [event['raw_data']['planet'] for event in events] == ['Venus']

    def test_the_whole_list_is_sorted_and_not_over(self):
        events = PlanetaryEventsService(48.85, 2.35, 50, 'Europe/Paris').get_planetary_events(days_ahead=60)
        moments = [datetime.fromisoformat(event.get('peak_time') or event['start_time']) for event in events]
        assert events and moments == sorted(moments)
        now = datetime.now(moments[0].tzinfo) - timedelta(minutes=5)
        for event in events:
            if event.get('end_time'):
                assert datetime.fromisoformat(event['end_time']) > now
