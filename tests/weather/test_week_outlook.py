"""The seven-night outlook: the darkness of each night, its score and summary, and the best night of the week."""

import datetime
import json
from datetime import UTC
from zoneinfo import ZoneInfo

import astronomy
import pandas as pd
import pytest

from weather import week_outlook
from weather.weather_astro import AstroWeatherAnalyzer, observation_scores
from weather.week_outlook import NIGHT_COUNT, best_night, compute_week_outlook, current_outlook, night_darkness

# Haute-Provence Observatory, the Indian Astronomical Observatory (clock a half hour off UTC), Tromso
OHP = {'id': 'ohp', 'latitude': 43.9308, 'longitude': 5.7133, 'elevation': 650, 'timezone': 'Europe/Paris'}
HANLE = {'id': 'hanle', 'latitude': 32.7794, 'longitude': 78.9642, 'elevation': 4500, 'timezone': 'Asia/Kolkata'}
TROMSO = {'id': 'tromso', 'latitude': 69.65, 'longitude': 18.96, 'elevation': 10, 'timezone': 'Europe/Oslo'}

GOOD_HOUR = {
    'temperature_2m': 8.0,
    'dew_point_2m': -4.0,
    'relative_humidity_2m': 40.0,
    'wind_speed_10m': 4.0,
    'wind_speed_80m': 5.0,
    'visibility': 60_000.0,
    'cloud_cover_low': 0.0,
    'cloud_cover_mid': 0.0,
    'cloud_cover_high': 0.0,
    'lifted_index': 6.0,
    'precipitation': 0.0,
    'precipitation_probability': 0.0,
    'wind_speed_500hPa': 25.0,
}
OVERCAST = {'cloud_cover_low': 100.0}
RAIN = {'cloud_cover_low': 30.0, 'precipitation': 0.4, 'precipitation_probability': 80.0}


def _forecast(now, hours=week_outlook.FORECAST_HOURS, changes=None, minute=0):
    """An hourly forecast from the current hour: good sky, except where ``changes(moment)`` says otherwise."""
    first = now.replace(minute=minute, second=0, microsecond=0)
    times = [first + datetime.timedelta(hours=offset) for offset in range(hours)]
    rows = [{**GOOD_HOUR, **((changes(moment) if changes else None) or {})} for moment in times]
    return pd.DataFrame({'datetime': pd.DatetimeIndex(times), **pd.DataFrame(rows).to_dict(orient='list')})


@pytest.fixture
def outlook_of(monkeypatch):
    """``outlook_of(location, now, **forecast options)``: the stored outlook of a made-up forecast."""

    def _run(location, now, **options):
        requested = []

        def _fetch(_self, forecast_hours):
            requested.append(forecast_hours)
            return {'location': {}, 'data': _forecast(now, **options)}

        monkeypatch.setattr(AstroWeatherAnalyzer, 'fetch_extended_weather_data', _fetch)
        stored = compute_week_outlook(location, now)
        assert requested == [week_outlook.FORECAST_HOURS]
        return stored

    return _run


def _local(location, *parts):
    return datetime.datetime(*parts, tzinfo=ZoneInfo(location['timezone'])).astimezone(UTC)


def _evening(location, moment):
    """The evening date of the night a moment belongs to."""
    return (moment.astimezone(ZoneInfo(location['timezone'])) - datetime.timedelta(hours=12)).date()


class TestDarkness:
    @pytest.mark.parametrize(
        ('location', 'night', 'darkness', 'limit'),
        [
            (OHP, datetime.date(2027, 1, 5), 'astronomical', -18.0),
            (OHP, datetime.date(2027, 6, 21), 'astronomical', -18.0),
            (HANLE, datetime.date(2027, 3, 28), 'astronomical', -18.0),
            (TROMSO, datetime.date(2027, 4, 5), 'nautical', -12.0),
            (TROMSO, datetime.date(2027, 4, 20), 'civil', -6.0),
        ],
    )
    def test_the_dark_hours_are_those_of_an_independent_ephemeris(self, location, night, darkness, limit):
        """Dusk and dawn agree with Astronomy Engine to a minute, whatever the kind of darkness."""
        result = night_darkness(location, night)
        assert result['darkness'] == darkness

        observer = astronomy.Observer(location['latitude'], location['longitude'], location['elevation'])
        noon = _local(location, night.year, night.month, night.day, 12)
        start = astronomy.Time.Make(*noon.timetuple()[:6])
        dusk = astronomy.SearchAltitude(astronomy.Body.Sun, observer, astronomy.Direction.Set, start, 1, limit)
        assert dusk is not None
        dawn = astronomy.SearchAltitude(astronomy.Body.Sun, observer, astronomy.Direction.Rise, dusk, 1, limit)
        assert dawn is not None
        for ours, theirs in ((result['start'], dusk), (result['end'], dawn)):
            assert abs(ours - theirs.Utc().replace(tzinfo=UTC)) < datetime.timedelta(minutes=1)
        assert result['dark_hours'] == pytest.approx((dawn.ut - dusk.ut) * 24, abs=0.03)

    def test_the_midnight_sun_has_no_darkness(self):
        result = night_darkness(TROMSO, datetime.date(2027, 6, 21))
        assert (result['darkness'], result['start'], result['dark_hours']) == ('none', None, 0.0)

    def test_moonless_hours_end_at_moonrise(self):
        """On 26 January 2027 the waning Moon rises within the night: the hours before it are moonless."""
        night = datetime.date(2027, 1, 26)
        result = night_darkness(OHP, night)
        observer = astronomy.Observer(OHP['latitude'], OHP['longitude'], OHP['elevation'])
        start = astronomy.Time.Make(*result['start'].timetuple()[:6])
        rise = astronomy.SearchAltitude(astronomy.Body.Moon, observer, astronomy.Direction.Rise, start, 1, 0.0)
        assert rise is not None
        before = (rise.Utc().replace(tzinfo=UTC) - result['start']).total_seconds() / 3600
        assert 0 < before < result['dark_hours']
        # The grid has a sample every ten minutes, and the Moon's parallax is nearly a degree
        assert result['moonless_hours'] == pytest.approx(before, abs=0.3)


class TestWeek:
    def test_seven_nights_and_one_in_reserve(self, outlook_of):
        """Eight nights are stored, each scored on its own dark hours; seven are shown."""
        now = _local(OHP, 2027, 1, 4, 15)
        stored = outlook_of(OHP, now)
        assert [night['date'] for night in stored['nights']] == [f'2027-01-{day:02d}' for day in range(4, 12)]
        assert all(night['available'] for night in stored['nights'])

        first = stored['nights'][0]
        start, end = (datetime.datetime.fromisoformat(first[key]) for key in ('start', 'end'))
        times = [datetime.datetime.fromisoformat(hour['time']) for hour in first['hours']]
        assert times[0] - start < datetime.timedelta(hours=1)
        assert end - times[-1] < datetime.timedelta(hours=1)
        assert len(times) == 12  # 19:00 to 6:00

        shown = current_outlook(stored, now)
        assert [night['date'] for night in shown['nights']] == [f'2027-01-{day:02d}' for day in range(4, 11)]
        assert json.loads(json.dumps(shown)) == shown

    def test_the_score_is_the_one_of_tonight_averaged_over_the_dark_hours(self, outlook_of):
        """A night is scored with the formula of the current conditions, half clear and half overcast here."""
        now = _local(OHP, 2027, 1, 4, 15)
        midnight = _local(OHP, 2027, 1, 5, 0)
        stored = outlook_of(OHP, now, changes=lambda moment: OVERCAST if moment >= midnight else None)
        night = stored['nights'][0]

        analyzer = AstroWeatherAnalyzer(location=OHP)
        expected = {}
        for name, changes in (('clear', {}), ('overcast', OVERCAST)):
            row = pd.DataFrame([{'datetime': now, **GOOD_HOUR, **changes}])
            expected[name] = float(observation_scores(analyzer.analyze_forecast(row)).iloc[0])
        clear = sum(1 for hour in night['hours'] if datetime.datetime.fromisoformat(hour['time']) < midnight)
        overcast = len(night['hours']) - clear
        mean = (clear * expected['clear'] + overcast * expected['overcast']) / len(night['hours'])
        assert clear and overcast
        assert night['score'] == pytest.approx(mean, abs=0.05)
        assert night['good_hours'] == clear
        assert night['hours'][0]['score'] == round(expected['clear'], 1)

    def test_daylight_does_not_count(self, outlook_of):
        """Rain all day and a clear night make a clear night."""

        def _rainy_day(moment):
            return RAIN if 8 <= moment.astimezone(ZoneInfo('Europe/Paris')).hour < 18 else None

        stored = outlook_of(OHP, _local(OHP, 2027, 1, 4, 15), changes=_rainy_day)
        assert {night['verdict'] for night in stored['nights']} == {'clear'}
        assert {night['precipitation_mm'] for night in stored['nights']} == {0.0}

    def test_after_midnight_the_first_night_is_the_one_in_progress(self, outlook_of):
        """At 2:00 the night that began yesterday is still tonight, with the hours that are left."""
        now = _local(OHP, 2027, 1, 5, 2, 20)
        stored = outlook_of(OHP, now)
        assert stored['nights'][0]['date'] == '2027-01-04'
        first_hour = datetime.datetime.fromisoformat(stored['nights'][0]['hours'][0]['time'])
        assert first_hour == _local(OHP, 2027, 1, 5, 2)
        assert all(night['available'] for night in stored['nights'])

    def test_after_dawn_the_first_night_is_the_coming_one(self, outlook_of):
        stored = outlook_of(OHP, _local(OHP, 2027, 1, 5, 7))
        assert stored['nights'][0]['date'] == '2027-01-05'

    def test_a_clock_half_an_hour_off_utc(self, outlook_of):
        """The forecast of an Indian site has its points at the local full hour: none is lost."""
        now = _local(HANLE, 2027, 1, 4, 15)
        stored = outlook_of(HANLE, now, minute=now.minute)
        assert all(night['available'] for night in stored['nights'][:NIGHT_COUNT])
        assert {hour['time'][14:16] for hour in stored['nights'][0]['hours']} == {'00'}

    def test_a_darkness_shorter_than_an_hour_uses_the_nearest_hour(self, monkeypatch, outlook_of):
        """Around midsummer the darkness can hold no full hour: the night is still summed up."""
        now = _local(OHP, 2027, 6, 20, 15)
        start = _local(OHP, 2027, 6, 21, 1, 10)
        darkness = {
            'darkness': 'astronomical',
            'start': start,
            'end': start + datetime.timedelta(minutes=30),
            'dark_hours': 0.5,
            'moonless_hours': 0.0,
            'moon_illumination_percent': 90.0,
            'grid_times': [now.timestamp(), now.timestamp() + 86400],
            'moon_altitudes': [20.0, 20.0],
        }
        monkeypatch.setattr(week_outlook, 'night_darkness', lambda _location, _night: darkness)
        night = outlook_of(OHP, now)['nights'][0]
        assert [hour['time'][11:16] for hour in night['hours']] == ['01:00']

    def test_an_hour_with_a_missing_value_is_left_out(self, outlook_of):
        """A gap is never read as a value: an unknown visibility would count as thick haze."""
        hole = _local(OHP, 2027, 1, 4, 23)
        stored = outlook_of(
            OHP, _local(OHP, 2027, 1, 4, 15), changes=lambda moment: {'visibility': None} if moment == hole else None
        )
        night = stored['nights'][0]
        assert hole not in [datetime.datetime.fromisoformat(hour['time']) for hour in night['hours']]
        assert night['available']
        assert night['score'] == stored['nights'][1]['score']

    def test_a_night_the_forecast_does_not_reach_is_not_summed_up(self, outlook_of):
        """A five-day forecast gives five nights, and says nothing of the others."""
        stored = outlook_of(OHP, _local(OHP, 2027, 1, 4, 15), hours=5 * 24)
        assert [night['available'] for night in stored['nights']] == [True] * 5 + [False] * 3
        late = stored['nights'][-1]
        assert late['verdict'] == 'no_data'
        assert 'score' not in late
        assert late['dark_hours'] > 11

    def test_the_midnight_sun_says_so(self, outlook_of):
        now = _local(TROMSO, 2027, 6, 15, 15)
        shown = current_outlook(outlook_of(TROMSO, now), now)
        assert {night['verdict'] for night in shown['nights']} == {'no_darkness'}
        assert shown['best_date'] is None

    def test_no_forecast_no_outlook(self, monkeypatch):
        monkeypatch.setattr(AstroWeatherAnalyzer, 'fetch_extended_weather_data', lambda *_a: None)
        assert compute_week_outlook(OHP) is None
        empty = {'location': {}, 'data': pd.DataFrame({'datetime': []})}
        monkeypatch.setattr(AstroWeatherAnalyzer, 'fetch_extended_weather_data', lambda *_a: empty)
        assert compute_week_outlook(OHP) is None


class TestVerdict:
    # Full Moon on 22 January 2027: up nearly all night, while on 7 January it is new
    MOONLIT, MOONLESS = (2027, 1, 22, 15), (2027, 1, 7, 15)

    @pytest.mark.parametrize(
        ('when', 'changes', 'verdict'),
        [
            (MOONLESS, {}, 'clear'),
            (MOONLIT, {}, 'clear_moon'),
            (MOONLESS, OVERCAST, 'overcast'),
            (MOONLESS, {'cloud_cover_low': 50.0}, 'cloudy'),
            (MOONLESS, RAIN, 'rain'),
            (MOONLESS, {'wind_speed_10m': 32.0, 'wind_speed_80m': 12.0}, 'windy'),
            (MOONLESS, {'relative_humidity_2m': 95.0, 'visibility': 8_000.0}, 'hazy'),
            (
                MOONLESS,
                {'wind_speed_80m': 90.0, 'lifted_index': -6.0, 'wind_speed_500hPa': 160.0, 'wind_speed_10m': 9.0},
                'turbulent',
            ),
        ],
    )
    def test_the_summary_names_what_matters(self, outlook_of, when, changes, verdict):
        night = outlook_of(OHP, _local(OHP, *when), changes=lambda _moment: changes)['nights'][0]
        assert night['verdict'] == verdict

    def test_the_dew_risk_is_the_worst_of_the_night(self, outlook_of):
        last_hour = _local(OHP, 2027, 1, 5, 6)
        night = outlook_of(
            OHP,
            _local(OHP, 2027, 1, 4, 15),
            changes=lambda moment: {'dew_point_2m': 7.5} if moment == last_hour else None,
        )['nights'][0]
        assert night['dew_risk'] == 'CRITICAL'
        assert night['hours'][0]['dew_risk'] == 'MINIMAL'


def _night(day, score, moonless=8.0, verdict='clear', available=True):
    start = datetime.datetime(2027, 1, day, 18, tzinfo=UTC)
    return {
        'date': start.date().isoformat(),
        'start': start.isoformat(),
        'end': (start + datetime.timedelta(hours=11)).isoformat(),
        'dark_hours': 11.0,
        'moonless_hours': moonless,
        'score': score,
        'verdict': verdict,
        'available': available,
    }


class TestBestNight:
    NOON = datetime.datetime(2027, 1, 4, 12, tzinfo=UTC)

    def _best(self, *nights, now=NOON):
        best = best_night(list(nights), now)
        return best['date'] if best else None

    def test_the_highest_score_wins(self):
        assert self._best(_night(4, 6.2), _night(5, 8.9), _night(6, 7.0)) == '2027-01-05'

    def test_the_moon_decides_between_close_scores(self):
        """A forecast does not tell 8.4 from 8.0: the night with more moonless hours is the better one."""
        assert self._best(_night(4, 8.4, moonless=1.0), _night(5, 8.0, moonless=7.0)) == '2027-01-05'
        assert self._best(_night(4, 8.4, moonless=1.0), _night(5, 7.0, moonless=7.0)) == '2027-01-04'

    def test_the_first_of_equals(self):
        assert self._best(_night(4, 8.0), _night(5, 8.0)) == '2027-01-04'

    def test_no_best_night_in_a_bad_week(self):
        assert self._best(_night(4, 5.9), _night(5, 3.0)) is None

    def test_a_night_with_rain_or_without_forecast_is_never_the_best(self):
        assert self._best(_night(4, 8.0, verdict='rain'), _night(5, 6.5)) == '2027-01-05'
        assert self._best(_night(4, 8.0, available=False)) is None

    def test_a_night_nearly_over_is_not_the_best(self):
        late = datetime.datetime(2027, 1, 5, 3, 30, tzinfo=UTC)
        assert self._best(_night(4, 9.0), _night(5, 7.0), now=late) == '2027-01-05'
        assert self._best(_night(4, 9.0), _night(5, 7.0), now=self.NOON) == '2027-01-04'


class TestCurrentOutlook:
    def test_nights_drop_off_as_they_end(self, outlook_of):
        """A stored outlook read the next morning starts with the coming night."""
        now = _local(OHP, 2027, 1, 4, 15)
        stored = outlook_of(OHP, now)
        before_dawn = current_outlook(stored, _local(OHP, 2027, 1, 5, 6))
        after_dawn = current_outlook(stored, _local(OHP, 2027, 1, 5, 7))
        assert before_dawn['nights'][0]['date'] == '2027-01-04'
        assert after_dawn['nights'][0]['date'] == '2027-01-05'
        assert len(after_dawn['nights']) == NIGHT_COUNT

    def test_a_night_without_darkness_ends_at_noon(self, outlook_of):
        now = _local(TROMSO, 2027, 6, 15, 15)
        stored = outlook_of(TROMSO, now)
        assert current_outlook(stored, _local(TROMSO, 2027, 6, 16, 11))['nights'][0]['date'] == '2027-06-15'
        assert current_outlook(stored, _local(TROMSO, 2027, 6, 16, 13))['nights'][0]['date'] == '2027-06-16'

    def test_nights_beyond_the_third_are_a_trend(self, outlook_of):
        now = _local(OHP, 2027, 1, 4, 15)
        nights = current_outlook(outlook_of(OHP, now), now)['nights']
        assert [night['confidence'] for night in nights] == ['forecast'] * 3 + ['trend'] * 4

    def test_each_night_says_whether_it_is_good(self):
        """What the notifications hold an announced night to: the rule best_night chooses from."""
        nights = [_night(4, 5.9), _night(5, 6.0), _night(6, 9.0, verdict='rain'), _night(7, None, available=False)]
        now = datetime.datetime(2027, 1, 4, 12, tzinfo=UTC)
        outlook = current_outlook({'timezone': 'UTC', 'nights': nights}, now)
        assert [night['good'] for night in outlook['nights']] == [False, True, False, False]

    def test_the_stored_outlook_is_left_untouched(self, outlook_of):
        """The cache entry is shared between request threads."""
        now = _local(OHP, 2027, 1, 4, 15)
        stored = outlook_of(OHP, now)
        before = json.dumps(stored)
        current_outlook(stored, now)
        assert json.dumps(stored) == before

    @pytest.mark.parametrize('stored', [None, {}, {'nights': []}])
    def test_nothing_stored(self, stored):
        assert current_outlook(stored) is None
