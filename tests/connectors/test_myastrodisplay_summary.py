"""The summary a MyAstroDisplay screen polls (connectors/myastrodisplay_summary.py)."""

import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

from connectors import myastrodisplay_summary as summary

PARIS = ZoneInfo('Europe/Paris')

HOME = {
    'id': 'home',
    'name': 'Garden',
    'latitude': 48.85,
    'longitude': 2.35,
    'timezone': 'Europe/Paris',
    'is_install_default': True,
}
DARK = {'id': 'dark', 'name': 'Dark site', 'latitude': 44.1, 'longitude': 6.2, 'timezone': 'Europe/Paris'}
FAR = {'id': 'far', 'name': 'Far', 'latitude': -30.0, 'longitude': -70.0, 'timezone': 'America/Santiago'}
CONFIG = {'locations': [HOME, DARK, FAR]}


def _user(admin=False, default=None, attributed=('home', 'dark'), language='fr', time_format='24h'):
    preferences = {
        'language': language,
        'time_format': time_format,
        'location': {'attributed_location_ids': list(attributed), 'default_location_id': default},
    }
    return SimpleNamespace(
        user_id='u1', username='alice', preferences=preferences, is_admin=lambda: admin, display_name='Alice'
    )


def _device(mode='default', ids=()):
    return {'id': 'd1', 'name': 'Desk', 'location_mode': mode, 'location_ids': list(ids)}


# 2026-12-09 21:30 in Paris
NOW = datetime(2026, 12, 9, 20, 30, tzinfo=UTC)


def _caches(location_id='home'):
    hourly = []
    start = datetime(2026, 12, 9, 17, 0, tzinfo=PARIS)
    for hour in range(16):
        when = start + timedelta(hours=hour)
        hourly.append(
            {
                'datetime': when.strftime('%Y-%m-%dT%H:%M:%S%z'),
                'observation_score': 2.0 + hour * 0.4,
                'is_day': 0,
            }
        )
    # The hour running at NOW (21:00 Paris) holds the current conditions
    hourly[4].update({'observation_score': 7.8, 'seeing_pickering': 6.0, 'transparency_score': 72.0})
    return {
        'astro_weather': {
            # Undated first row of the cache: never read as "now"
            'current_conditions': {'observation_score': 1.0, 'seeing_pickering': 1.0, 'transparency_score': 1.0},
            'hourly_data': hourly,
        },
        'weather_forecast': {'hourly': [{'date': '2026-12-09T20:00:00+00:00', 'cloud_cover': 12.4}]},
        'sun_report': {
            'sun': {
                'sunset': '2026-12-09 16:55',
                'civil_dusk': '2026-12-09 17:30',
                'nautical_dusk': '2026-12-09 18:05',
                'astronomical_dusk': '2026-12-09 18:41',
                'astronomical_dawn': '2026-12-10 06:52',
                'nautical_dawn': '2026-12-10 07:28',
                'civil_dawn': '2026-12-10 08:03',
                'sunrise': '2026-12-10 08:38',
            }
        },
        'moon_report': {
            'moon': {
                'illumination_percent': 61.2,
                'next_moonrise': '2026-12-10T11:10:00+00:00',
                'next_moonset': '2026-12-09T22:58:00+00:00',
            }
        },
        'best_window_practical': {'best_window': {'start': '2026-12-09 22:00', 'end': '2026-12-10 03:30'}},
        # 48 h from the noon before, every 30 min; sample i holds i + 0.4 (Sun) and -i - 0.4 (Moon)
        'horizon_graph': {
            'sky_track': {
                'start': '2026-12-08T12:00:00+01:00',
                'step_min': 30,
                'sun': [i + 0.4 for i in range(97)],
                'moon': [-i - 0.4 for i in range(97)],
            }
        },
    }


@pytest.fixture
def caches(monkeypatch):
    data = {'home': _caches(), 'dark': _caches()}
    monkeypatch.setattr(summary, '_cache', lambda name, lid: (data.get(lid) or {}).get(name))
    monkeypatch.setattr(summary, '_event_blocks', lambda location, language, now, manager: ([], []))
    monkeypatch.setattr(summary, '_plan_block', lambda user_id, username, config: None)
    return data


@pytest.fixture
def fresh_posix_tz():
    """posix_tz() is memoised: start and end each test with an empty cache."""
    summary.posix_tz.cache_clear()
    yield
    summary.posix_tz.cache_clear()


class TestSmallHelpers:
    def test_unknown_timezone_is_utc(self):
        """A location timezone Python does not know is read as UTC."""
        assert summary._tz('Mars/Olympus_Mons') is UTC
        assert summary._tz(None) == ZoneInfo('UTC')

    def test_a_timestamp_that_does_not_parse_is_none(self, monkeypatch):
        """A cache timestamp that cannot be read back as a date gives None, not an error."""
        monkeypatch.setattr(summary, 'to_iso', lambda _value, _tz: 'not-a-date')
        assert summary._local('2026-12-09 21:00', PARIS) is None

    def test_rows_that_are_not_objects_have_no_time(self):
        """A forecast row that is not an object carries no time."""
        assert summary._row_time(['2026-12-09T20:00:00+00:00']) is None

    def test_undated_rows_are_skipped_when_picking_the_nearest(self):
        """A row without a date is never chosen as the nearest forecast row."""
        dated = {'date': '2026-12-09T20:00:00+00:00', 'cloud_cover': 10}
        assert summary._nearest_row([{'cloud_cover': 99}, dated], NOW) is dated

    def test_the_current_row_is_the_latest_hour_whatever_the_order(self):
        """The current hour is the latest one not after now, even when an earlier row comes after it."""
        latest = {'date': '2026-12-09T20:00:00+00:00'}
        earlier = {'date': '2026-12-09T19:30:00+00:00'}
        assert summary._current_row([latest, earlier], NOW) is latest


class TestCache:
    def test_returns_the_cached_data(self, monkeypatch):
        """The data of the location's cache entry is returned."""
        from cache import cache_store

        monkeypatch.setattr(cache_store, 'load_location_cache', lambda name, lid: {'data': {'name': name, 'lid': lid}})
        assert summary._cache('moon_report', 'home') == {'name': 'moon_report', 'lid': 'home'}

    @pytest.mark.parametrize('entry', [None, {}, {'data': ['not', 'an', 'object']}])
    def test_a_missing_or_malformed_entry_is_none(self, monkeypatch, entry):
        """No entry, or data that is not an object, gives None."""
        from cache import cache_store

        monkeypatch.setattr(cache_store, 'load_location_cache', lambda name, lid: entry)
        assert summary._cache('moon_report', 'home') is None

    def test_a_failing_cache_read_is_none(self, monkeypatch):
        """An error reading the cache is logged and gives None instead of failing the summary."""
        from cache import cache_store

        def _broken(name, lid):
            raise OSError('astro_cache.json unreadable')

        monkeypatch.setattr(cache_store, 'load_location_cache', _broken)
        assert summary._cache('moon_report', 'home') is None


class TestVerdict:
    @pytest.mark.parametrize(
        'score, expected', [(None, 'unknown'), (0, 'nogo'), (39, 'nogo'), (40, 'bof'), (59, 'bof'), (60, 'go')]
    )
    def test_thresholds(self, score, expected):
        """go from 60, bof from 40, the web sky widget's thresholds on a 0-100 scale."""
        assert summary.verdict(score) == expected


class TestHourlyWindow:
    def test_evening_takes_tonight(self):
        """At 21:00 the window is today 18:00 -> tomorrow 06:00."""
        start, end = summary.hourly_window(datetime(2026, 12, 9, 21, 0, tzinfo=PARIS))
        assert start == datetime(2026, 12, 9, 18, 0, tzinfo=PARIS)
        assert end == datetime(2026, 12, 10, 6, 0, tzinfo=PARIS)

    def test_after_midnight_keeps_the_running_night(self):
        """At 02:00 the window is still the night that started yesterday evening."""
        start, _end = summary.hourly_window(datetime(2026, 12, 10, 2, 0, tzinfo=PARIS))
        assert start == datetime(2026, 12, 9, 18, 0, tzinfo=PARIS)

    def test_daytime_looks_at_the_coming_night(self):
        """At 10:00 the window is the coming evening."""
        start, _end = summary.hourly_window(datetime(2026, 12, 10, 10, 0, tzinfo=PARIS))
        assert start == datetime(2026, 12, 10, 18, 0, tzinfo=PARIS)


class TestAlignedNight:
    def test_tomorrows_dusk_is_moved_back_onto_the_window(self):
        """After midnight the sun report already holds tomorrow's dusk: it is moved back a day."""
        start = datetime(2026, 12, 9, 18, 0, tzinfo=PARIS)
        dusk = datetime(2026, 12, 10, 18, 41, tzinfo=PARIS)
        dawn = datetime(2026, 12, 11, 6, 52, tzinfo=PARIS)
        aligned = summary._aligned_night(dusk, dawn, start, start + timedelta(hours=12))
        assert aligned == (datetime(2026, 12, 9, 18, 41, tzinfo=PARIS), datetime(2026, 12, 10, 6, 52, tzinfo=PARIS))

    def test_a_morning_dawn_is_moved_after_dusk(self):
        """In the evening the report can still hold this morning's dawn: it goes to tomorrow."""
        start = datetime(2026, 12, 9, 18, 0, tzinfo=PARIS)
        dusk = datetime(2026, 12, 9, 18, 41, tzinfo=PARIS)
        dawn = datetime(2026, 12, 9, 6, 50, tzinfo=PARIS)
        _dusk, aligned_dawn = summary._aligned_night(dusk, dawn, start, start + timedelta(hours=12))
        assert aligned_dawn == datetime(2026, 12, 10, 6, 50, tzinfo=PARIS)

    def test_missing_bounds_stay_missing(self):
        """No astronomical night (high-latitude summer): no bounds."""
        start = datetime(2026, 6, 21, 18, 0, tzinfo=PARIS)
        assert summary._aligned_night(None, None, start, start) == (None, None)


class TestResolveLocations:
    def test_default_follows_the_users_default(self):
        """Default mode uses the user's default location."""
        assert summary.resolve_locations(CONFIG, _user(default='dark'), _device()) == ('default', [DARK])

    def test_default_without_preference_is_the_install_default(self):
        """No default of their own: the instance's default location."""
        assert summary.resolve_locations(CONFIG, _user(), _device()) == ('default', [HOME])

    def test_fixed_location(self):
        """A fixed location the user can see is used."""
        assert summary.resolve_locations(CONFIG, _user(), _device('fixed', ['dark'])) == ('fixed', [DARK])

    def test_lost_access_falls_back_to_default(self):
        """A fixed location the user can no longer see falls back to their default."""
        assert summary.resolve_locations(CONFIG, _user(), _device('fixed', ['far'])) == ('default', [HOME])

    def test_rotation_keeps_the_accessible_ones(self):
        """Rotation shows every accessible location of the list, in order."""
        mode, locations = summary.resolve_locations(CONFIG, _user(), _device('rotation', ['dark', 'home']))
        assert mode == 'rotation'
        assert locations == [DARK, HOME]

    def test_rotation_left_with_one_location_falls_back(self):
        """A rotation reduced to a single accessible location is no rotation any more."""
        assert summary.resolve_locations(CONFIG, _user(), _device('rotation', ['dark', 'far']))[0] == 'default'

    def test_install_default_out_of_reach_gives_the_first_accessible(self):
        """When neither the user's default nor the install default is accessible, the first accessible one is used."""
        assert summary.resolve_locations(CONFIG, _user(attributed=('dark',)), _device()) == ('default', [DARK])

    def test_an_instance_without_locations_falls_back_to_the_built_in_default(self):
        """With no location configured at all, the screen still gets the built-in default location."""
        from utils.repo_config import get_install_default_location

        empty = {'locations': []}
        assert summary.resolve_locations(empty, _user(), _device()) == (
            'default',
            [get_install_default_location(empty)],
        )

    def test_admins_see_every_location(self):
        """An admin may point a screen at any location."""
        result = summary.resolve_locations(CONFIG, _user(admin=True, attributed=()), _device('fixed', ['far']))
        assert result == ('fixed', [FAR])


class TestPosixTz:
    @pytest.mark.parametrize(
        ('name', 'expected'),
        [
            ('Europe/Paris', 'CET-1CEST,M3.5.0,M10.5.0/3'),
            ('America/New_York', 'EST5EDT,M3.2.0,M11.1.0'),
            ('Asia/Tokyo', 'JST-9'),
            ('UTC', 'UTC0'),
        ],
    )
    def test_known_zones(self, name, expected):
        """An IANA zone maps to the POSIX rule the ESP32's newlib understands."""
        assert summary.posix_tz(name) == expected

    @pytest.mark.parametrize('name', ['Mars/Olympus_Mons', '../etc/passwd', ''])
    def test_unknown_or_unsafe_zones_give_none(self, name):
        """An unknown zone, or a name that tries to leave the zone directory, gives None."""
        assert summary.posix_tz(name) is None

    def test_a_path_like_zone_name_is_refused_even_if_python_accepts_it(self, monkeypatch, fresh_posix_tz):
        """A name with empty, '.' or '..' parts is never turned into a file path."""
        monkeypatch.setattr(summary, 'ZoneInfo', lambda _name: None)
        assert summary.posix_tz('Europe/../../etc/passwd') is None
        assert summary.posix_tz('Europe//Paris') is None

    def test_the_rule_is_read_from_the_system_zone_directory(self, monkeypatch, tmp_path, fresh_posix_tz):
        """With a system zoneinfo directory, the zone file there is read; roots without it are skipped."""
        empty_root = tmp_path / 'empty'
        empty_root.mkdir()
        system_root = tmp_path / 'zoneinfo'
        (system_root / 'Europe').mkdir(parents=True)
        (system_root / 'Europe' / 'Paris').write_bytes(b'TZif2' + b'\x00' * 40 + b'\nTEST-1\n')
        monkeypatch.setattr(summary.zoneinfo, 'TZPATH', (str(empty_root), str(system_root)))
        assert summary.posix_tz('Europe/Paris') == 'TEST-1'

    def test_without_any_zone_data_file_the_rule_is_none(self, monkeypatch, tmp_path, fresh_posix_tz):
        """A zone found in neither the system directory nor the tzdata package gives None."""
        monkeypatch.setattr(summary.zoneinfo, 'TZPATH', (str(tmp_path),))

        def _no_tzdata(_package):
            raise ModuleNotFoundError('tzdata')

        monkeypatch.setattr(summary.resources, 'files', _no_tzdata)
        assert summary.posix_tz('Europe/Paris') is None

    def test_a_footer_that_is_not_ascii_is_none(self):
        """A footer that does not decode as ASCII is not taken for a POSIX rule."""
        assert summary._tzif_footer(b'TZif2' + b'\x00' * 40 + b'\n\xff\xfe\n') is None

    def test_tzif_footer_needs_version_2(self):
        """A version 1 TZif file has no footer rule; garbage is not mistaken for one."""
        assert summary._tzif_footer(b'TZif\x00' + b'\x00' * 40 + b'\nCET-1\n') is None
        assert summary._tzif_footer(b'not a tzif file') is None
        assert summary._tzif_footer(b'TZif2' + b'\x00' * 40 + b'\nJST-9\n') == 'JST-9'


class TestBuildSummary:
    def test_the_main_blocks(self, caches):
        """Score, verdict, night, moon and hourly bars come from the location's caches."""
        result = summary.build_summary(CONFIG, _user(), _device(), 300, now=NOW)
        assert result['api'] == summary.API_VERSION
        assert result['next_poll_s'] == 300
        assert result['location'] == {
            'id': 'home',
            'name': 'Garden',
            'tz': 'Europe/Paris',
            'tz_posix': 'CET-1CEST,M3.5.0,M10.5.0/3',
        }
        assert result['now'] == {'score': 78, 'verdict': 'go', 'clouds_pct': 12, 'seeing': 6.0, 'transparency': 72.0}
        assert result['night']['astro_dusk'] == '18:41'
        assert result['night']['astro_dawn'] == '06:52'
        assert result['night']['moon'] == {
            'phase_pct': 61,
            'rise': '12:10',
            'set': '23:58',
            'waxing': None,
            'next_new': None,
            'next_full': None,
        }
        assert result['tonight']['best_start'] == '22:00'
        assert result['tonight']['best_end'] == '03:30'
        assert result['language'] == 'fr'
        assert result['time_format'] == '24h'

    def test_night_carries_every_twilight(self, caches):
        """Sunset, three dusks, three dawns and sunrise, as local HH:MM, so the screen names the sky phase."""
        night = summary.build_summary(CONFIG, _user(), _device(), 300, now=NOW)['night']
        assert {field: night[field] for field in summary.TWILIGHT_FIELDS} == {
            'sunset': '16:55',
            'civil_dusk': '17:30',
            'nautical_dusk': '18:05',
            'astro_dusk': '18:41',
            'astro_dawn': '06:52',
            'nautical_dawn': '07:28',
            'civil_dawn': '08:03',
            'sunrise': '08:38',
        }

    def test_twilight_the_sun_never_reaches_is_null(self, caches):
        """In polar summer the sun report has no astronomical or nautical twilight: those times are null."""
        sun = caches['home']['sun_report']['sun']
        for field in ('nautical_dusk', 'astronomical_dusk', 'astronomical_dawn', 'nautical_dawn'):
            sun[field] = 'Not found'
        night = summary.build_summary(CONFIG, _user(), _device(), 300, now=NOW)['night']
        assert night['nautical_dusk'] is None and night['astro_dusk'] is None
        assert night['astro_dawn'] is None and night['nautical_dawn'] is None
        assert night['civil_dusk'] == '17:30' and night['civil_dawn'] == '08:03'

    def test_display_settings(self, caches):
        """The screen gets its display settings, the defaults when the user never set them."""
        assert summary.build_summary(CONFIG, _user(), _device(), 300, now=NOW)['display'] == {
            'brightness_pct': 80,
            'dim': None,
            'rotation': 0,
            'carousel': None,
        }
        dimmed = {
            'brightness_pct': 60,
            'dim': {'start': '23:00', 'end': '06:30', 'brightness_pct': 15},
            'rotation': 180,
            'carousel': {'interval_s': 60},
        }
        device = {**_device(), 'display': dimmed}
        result = summary.build_summary(CONFIG, _user(), device, 300, now=NOW)
        assert result['display'] == dimmed
        assert summary.etag(result) != summary.etag(summary.build_summary(CONFIG, _user(), _device(), 300, now=NOW))

    def test_hourly_bars_cover_18_to_06(self, caches):
        """Twelve bars, 18:00 to 05:00, night flagged between astronomical dusk and dawn."""
        hourly = summary.build_summary(CONFIG, _user(), _device(), 300, now=NOW)['hourly']
        assert [bar['t'] for bar in hourly] == [f'{h:02d}:00' for h in (*range(18, 24), *range(0, 6))]
        assert hourly[0]['night'] is False  # 18:00-19:00, middle 18:30 before the 18:41 dusk
        assert hourly[1]['night'] is True
        assert hourly[0]['score'] == 24  # 2.0 + 1 * 0.4 at 18:00 -> 2.4 -> 24
        assert all(bar['night'] for bar in hourly[1:])

    def test_tonight_is_the_best_dark_hour(self, caches):
        """Tonight's score is the best hour of the dark part of the window."""
        result = summary.build_summary(CONFIG, _user(), _device(), 300, now=NOW)
        assert result['tonight']['score'] == max(bar['score'] for bar in result['hourly'] if bar['night'])

    def test_labels_arrive_translated(self, caches):
        """The firmware ships no translations: every label comes in the user's language."""
        labels = summary.build_summary(CONFIG, _user(language='fr'), _device(), 300, now=NOW)['labels']
        assert set(labels) == set(summary.LABEL_KEYS)
        assert labels['tonight'] == 'Cette nuit'
        assert labels['decimal_separator'] == ','
        assert set(summary.SETUP_LABEL_KEYS) <= set(labels)  # a revoked screen pairs again in its user's language
        assert all(value and not value.startswith('myastrodisplay.') for value in labels.values())

    def test_no_coordinates_leave_the_server(self, caches):
        """The payload names the location but never carries its coordinates."""
        text = json.dumps(summary.build_summary(CONFIG, _user(), _device('rotation', ['home', 'dark']), 300, now=NOW))
        for coordinate in ('48.85', '2.35', '44.1', '6.2', 'latitude', 'longitude'):
            assert coordinate not in text

    def test_rotation_adds_one_block_per_location(self, caches):
        """In rotation every location gets its own now/tonight block, the main one first."""
        result = summary.build_summary(CONFIG, _user(), _device('rotation', ['dark', 'home']), 300, now=NOW)
        assert result['location_mode'] == 'rotation'
        assert [block['location']['id'] for block in result['rotation']] == ['dark', 'home']
        assert result['rotation'][0]['now']['verdict'] == 'go'

    def test_rotation_entries_carry_their_own_night(self, caches):
        """Each rotated location gets the twilight of its own sun report."""
        caches['dark']['sun_report']['sun']['astronomical_dusk'] = '2026-12-09 18:50'
        result = summary.build_summary(CONFIG, _user(), _device('rotation', ['home', 'dark']), 300, now=NOW)
        assert [block['night']['astro_dusk'] for block in result['rotation']] == ['18:41', '18:50']
        assert result['rotation'][0]['night'] == result['night']

    def test_a_stale_cache_gives_null_now(self, caches):
        """After a restart on a days-old cache, "now" is unknown rather than old conditions shown as current."""
        later = NOW + timedelta(days=3)
        result = summary.build_summary(CONFIG, _user(), _device(), 300, now=later)
        assert result['now'] == {
            'score': None,
            'verdict': 'unknown',
            'clouds_pct': None,
            'seeing': None,
            'transparency': None,
        }

    def test_not_ready_before_the_first_cache_run(self, monkeypatch):
        """No cache yet for the location: SummaryNotReady (the API answers 503)."""
        monkeypatch.setattr(summary, '_cache', lambda name, lid: None)
        with pytest.raises(summary.SummaryNotReady):
            summary.build_summary(CONFIG, _user(), _device(), 300, now=NOW)

    def test_missing_values_are_null(self, caches):
        """A cache without a value gives null, never an invented number."""
        caches['home']['astro_weather']['hourly_data'] = []
        caches['home']['weather_forecast'] = {}
        now = summary.build_summary(CONFIG, _user(), _device(), 300, now=NOW)['now']
        assert now == {'score': None, 'verdict': 'unknown', 'clouds_pct': None, 'seeing': None, 'transparency': None}


class TestHourlyBlock:
    def test_rows_without_an_object_a_time_or_a_day_flag(self, caches):
        """Rows that are not objects or carry no time are skipped; a row without is_day still gives its score."""
        hourly = caches['home']['astro_weather']['hourly_data']
        hourly[5] = {**hourly[5], 'is_day': None}
        hourly.extend(['garbage', {'observation_score': 9.9}])
        bars = summary._hourly_block('home', PARIS, NOW)
        assert len(bars) == summary.HOURLY_BARS
        assert all(bar['score'] != 99 for bar in bars)


class TestPlanBlock:
    @staticmethod
    def _payload(inside_night, done=(False, False, False), current='e2'):
        entries = [
            {
                'id': f'e{i + 1}',
                'name': name,
                'done': done[i],
                'timeline_start': f'2026-12-09T{19 + i}:30:00+00:00',
                'timeline_end': f'2026-12-09T{20 + i}:30:00+00:00',
            }
            for i, name in enumerate(('M 42', 'NGC 2244', 'M 1'))
        ]
        return {
            'state': 'current',
            'plan': {'location_id': 'home', 'combination_id': 'c1', 'entries': entries},
            'timeline': {
                'is_inside_night': inside_night,
                'current_target_id': current if inside_night else None,
                'progress_percent': 42.7 if inside_night else 0,
            },
            'current_banner': {'name': 'NGC 2244', 'timeline_end': '2026-12-09T21:30:00+00:00'} if inside_night else {},
        }

    def _block(self, monkeypatch, payloads):
        from observation import plan_my_night

        monkeypatch.setattr(plan_my_night, 'list_user_plan_combination_ids', lambda _uid: list(payloads))
        monkeypatch.setattr(
            plan_my_night, 'get_plan_with_timeline', lambda _uid, _name, combination_id: payloads[combination_id]
        )
        monkeypatch.setattr(summary, '_combination_name', lambda _uid, _cid: 'Lunette 72ED')
        return summary._plan_block('u1', 'alice', CONFIG)

    def test_an_upcoming_plan_says_when_it_starts(self, monkeypatch):
        """Before its night, the plan gives its first target's start and its last target's end, local time."""
        plan = self._block(monkeypatch, {'c1': self._payload(inside_night=False)})
        assert plan['state'] == 'upcoming'
        assert (plan['starts'], plan['ends']) == ('20:30', '23:30')
        assert (plan['target'], plan['next']) == (None, 'M 42')
        assert (plan['name'], plan['location_name'], plan['targets_total'], plan['others']) == (
            'Lunette 72ED',
            'Garden',
            3,
            0,
        )

    def test_a_running_plan(self, monkeypatch):
        """Inside its night: current target, the next one, progress and the done count."""
        plan = self._block(monkeypatch, {'c1': self._payload(inside_night=True, done=(True, False, False))})
        assert plan['state'] == 'in_progress'
        assert (plan['target'], plan['target_ends'], plan['next']) == ('NGC 2244', '22:30', 'M 1')
        assert (plan['progress_pct'], plan['targets_done'], plan['starts']) == (43, 1, '20:30')  # 42.7 rounded

    @pytest.mark.parametrize(
        ('site_available', 'location_id', 'expected'),
        [(True, 'home', 'Garden'), (False, 'home', 'Old name'), (True, 'deleted', 'Old name')],
    )
    def test_the_place_keeps_its_name_without_the_preset(self, monkeypatch, site_available, location_id, expected):
        """The live name of the preset is shown while the user can use it, else the name the plan was made with."""
        payload = self._payload(inside_night=False)
        payload['site_available'] = site_available
        payload['plan'].update(location_id=location_id, location_name='Old name')
        assert self._block(monkeypatch, {'c1': payload})['location_name'] == expected

    def test_the_running_plan_wins_and_the_others_are_counted(self, monkeypatch):
        """With two plans tonight the running one is shown, the other counted in ``others``."""
        plan = self._block(
            monkeypatch, {'c1': self._payload(inside_night=False), 'c2': self._payload(inside_night=True)}
        )
        assert (plan['state'], plan['others']) == ('in_progress', 1)

    def test_a_current_target_missing_from_the_entries_keeps_every_open_one_upcoming(self, monkeypatch):
        """When the running target is not in the entries, every target not done is still to come."""
        plan = self._block(monkeypatch, {'c1': self._payload(inside_night=True, current='gone')})
        assert plan['next'] == 'M 42'

    def test_a_failing_plan_read_gives_no_block(self, monkeypatch):
        """An error reading the user's plans is logged and the screen shows no plan."""
        from observation import plan_my_night

        def _broken(_user_id):
            raise RuntimeError('database is locked')

        monkeypatch.setattr(plan_my_night, 'list_user_plan_combination_ids', _broken)
        assert summary._plan_block('u1', 'alice', CONFIG) is None

    def test_no_plan_tonight(self, monkeypatch):
        """A plan that is not tonight's (state other than current) gives no block."""
        assert self._block(monkeypatch, {'c1': {**self._payload(inside_night=False), 'state': 'past'}}) is None

    def test_start_falls_back_to_the_night_start(self):
        """Without target times, the start is the plan's night start."""
        payload = {'plan': {'entries': [{'id': 'e1'}], 'night_start': '2026-12-09T18:41:00+00:00'}}
        assert summary._plan_start(payload) == '2026-12-09T18:41:00+00:00'


class TestCombinationName:
    def test_no_combination(self):
        """A plan without an equipment combination has no name."""
        assert summary._combination_name('u1', None) is None

    @pytest.mark.parametrize(
        ('combination', 'expected'), [({'name': 'Lunette 72ED'}, 'Lunette 72ED'), ({}, None), (None, None)]
    )
    def test_the_name_of_the_combination(self, monkeypatch, combination, expected):
        """The combination's name, or None when it is unknown or unnamed."""
        from equipment import equipment_profiles

        monkeypatch.setattr(equipment_profiles, 'get_combination', lambda _uid, _cid: combination)
        assert summary._combination_name('u1', 'c1') == expected

    def test_a_failing_lookup_gives_none(self, monkeypatch):
        """An error looking the combination up is logged and gives no name."""
        from equipment import equipment_profiles

        def _broken(_uid, _cid):
            raise RuntimeError('database is locked')

        monkeypatch.setattr(equipment_profiles, 'get_combination', _broken)
        assert summary._combination_name('u1', 'c1') is None


class TestEtag:
    def test_generated_at_does_not_change_the_etag(self, caches):
        """Two summaries differing only by their generation time share an ETag (304)."""
        first = summary.build_summary(CONFIG, _user(), _device(), 300, now=NOW)
        second = dict(first, generated_at='2030-01-01T00:00:00+00:00')
        assert summary.etag(first) == summary.etag(second)

    def test_a_change_changes_the_etag(self, caches):
        """Any other change moves the ETag."""
        first = summary.build_summary(CONFIG, _user(), _device(), 300, now=NOW)
        second = dict(first, now={**first['now'], 'score': 10})
        assert summary.etag(first) != summary.etag(second)


class TestSkyTrack:
    def test_the_noon_to_noon_window_of_tonight(self, caches):
        """At 21:30 the screen gets the 24 h from today's noon, 49 whole-degree samples."""
        track = summary.build_summary(CONFIG, _user(), _device(), 300, now=NOW)['sky_track']
        start = datetime(2026, 12, 9, 12, tzinfo=PARIS)
        assert track['start'] == '2026-12-09T12:00:00+01:00'
        assert track['start_at'] == int(start.timestamp())
        assert track['step_min'] == 30
        assert track['sun'] == list(range(48, 97))
        assert track['moon'] == [-i for i in range(48, 97)]

    def test_before_noon_the_window_of_the_night_running(self, caches):
        """At 05:00 the next morning it is still the window opened yesterday at noon."""
        morning = datetime(2026, 12, 10, 4, 0, tzinfo=UTC)
        assert summary._sky_track_block('home', PARIS, morning)['start'] == '2026-12-09T12:00:00+01:00'
        assert summary._sky_track_block('home', PARIS, NOW) == summary._sky_track_block('home', PARIS, morning)

    def test_only_the_main_location_carries_it(self, caches):
        """Rotation entries have no sky_track: it is a top-level block."""
        result = summary.build_summary(CONFIG, _user(), _device('rotation', ['home', 'dark']), 300, now=NOW)
        assert result['sky_track'] is not None
        assert all('sky_track' not in entry for entry in result['rotation'])

    def test_a_sample_that_is_not_a_number_is_null(self, caches):
        """A missing altitude is sent as null, the rest of the curve stays."""
        caches['home']['horizon_graph']['sky_track']['moon'][50] = None
        track = summary._sky_track_block('home', PARIS, NOW)
        assert track['moon'][2] is None
        assert track['moon'][3] == -51

    @pytest.mark.parametrize(
        'change',
        [
            {'start': '2026-12-10T12:00:00+01:00'},  # opens after the window
            {'start': '2026-12-08T12:10:00+01:00'},  # off the 30-minute grid
            {'sun': [1.0] * 60},  # too short to cover the window
            {'step_min': 0},
            {'start': None},
        ],
    )
    def test_null_when_the_cache_does_not_cover_the_window(self, caches, change):
        """An unusable track gives a null block, never a partial or shifted curve."""
        caches['home']['horizon_graph']['sky_track'].update(change)
        assert summary._sky_track_block('home', PARIS, NOW) is None

    def test_null_without_the_cache(self, caches):
        """No horizon_graph cache yet: the block is null."""
        del caches['home']['horizon_graph']
        assert summary._sky_track_block('home', PARIS, NOW) is None


class TestEvents:
    def test_tonights_events_with_their_reminder(self, monkeypatch):
        """Events between now and 06:00 are listed soonest first, ISS passes with a 10-minute reminder."""

        class FakeAggregator:
            def __init__(self, lat, lon, tz, language):
                assert language == 'fr'

            def aggregate_all_events(self, **_caches):
                return {
                    'upcoming_events': [
                        {
                            'event_type': 'Planetary Opposition',
                            'title': 'Opposition',
                            'peak_time': '2026-12-12T22:00:00',
                        },
                        {'event_type': 'ISS Pass', 'title': 'Passage ISS', 'start_time': '2026-12-09T22:42:00+01:00'},
                        {'event_type': 'Aurora', 'title': 'Aurore', 'peak_time': '2026-12-09T23:30:00+01:00'},
                        {'event_type': 'Moon Phase', 'title': 'Old', 'peak_time': '2026-12-09T12:00:00+01:00'},
                    ]
                }

        monkeypatch.setattr('utils.events_aggregator.EventsAggregator', FakeAggregator)
        monkeypatch.setattr(summary, '_cache', lambda name, lid: None)
        events = summary._event_blocks(HOME, 'fr', NOW, None)[0]
        assert [e['kind'] for e in events] == ['iss_pass', 'aurora']
        assert events[0]['t'] == '22:42'
        assert events[0]['alert_min'] == 10
        assert events[1]['alert_min'] is None

    @pytest.mark.parametrize(
        ('planet', 'planet2', 'bodies'),
        [
            ('Jupiter', None, ['jupiter']),
            ('Venus', 'Saturn', ['venus', 'saturn']),
            ('Mars', 'Regulus', ['mars']),
            ('Regulus', None, []),
            (None, None, []),
        ],
    )
    def test_events_name_their_planets(self, monkeypatch, planet, planet2, bodies):
        """``bodies`` holds the planets of the event in order, never a star."""
        event = {
            'event_type': 'Planetary Conjunction',
            'title': 'Event',
            'peak_time': '2026-12-09T23:30:00+01:00',
            'planet': planet,
            'planet2': planet2,
        }
        monkeypatch.setattr(summary, '_aggregated_events', lambda location, language: [event])
        assert summary._event_blocks(HOME, 'fr', NOW, None)[0][0]['bodies'] == bodies

    def test_events_that_cannot_be_computed_give_an_empty_list(self, monkeypatch):
        """An error in the events aggregator leaves the events block empty instead of failing the summary."""

        class BrokenAggregator:
            def __init__(self, lat, lon, tz, language):
                raise RuntimeError('ephemeris missing')

        monkeypatch.setattr('utils.events_aggregator.EventsAggregator', BrokenAggregator)
        monkeypatch.setattr(summary, '_cache', lambda name, lid: None)
        assert summary._event_blocks(HOME, 'fr', NOW, None)[0] == []

    def test_entries_that_are_not_objects_are_skipped(self, monkeypatch):
        """An upcoming entry that is not an object is ignored."""

        class FakeAggregator:
            def __init__(self, lat, lon, tz, language):
                pass

            def aggregate_all_events(self, **_caches):
                return {
                    'upcoming_events': [
                        'garbage',
                        {'event_type': 'ISS Pass', 'title': 'ISS', 'start_time': '2026-12-09T22:42:00+01:00'},
                    ]
                }

        monkeypatch.setattr('utils.events_aggregator.EventsAggregator', FakeAggregator)
        monkeypatch.setattr(summary, '_cache', lambda name, lid: None)
        assert [e['kind'] for e in summary._event_blocks(HOME, 'fr', NOW, None)[0]] == ['iss_pass']

    @staticmethod
    def _day_level_events(monkeypatch, sun, now=datetime(2026, 12, 9, 12, 0, tzinfo=UTC), upcoming=None):
        """Run the events block (13:00 Paris on 2026-12-09 by default) with night-long events and ``sun``."""
        if upcoming is None:
            upcoming = [
                # A shower's real maximum, in the afternoon: tonight is the nearest night
                {'event_type': 'Meteor Shower', 'title': 'Geminides', 'peak_time': '2026-12-09T14:49:00+01:00'},
                # A comet's noon-UTC marker of its perihelion day
                {'event_type': 'Comet Appearance', 'title': 'Comete', 'peak_time': '2026-12-09T13:00:00+01:00'},
                {'event_type': 'Meteor Shower', 'title': 'Demain', 'peak_time': '2026-12-10T13:00:00+01:00'},
            ]

        class FakeAggregator:
            def __init__(self, lat, lon, tz, language):
                pass

            def aggregate_all_events(self, **_caches):
                return {'upcoming_events': upcoming}

        monkeypatch.setattr('utils.events_aggregator.EventsAggregator', FakeAggregator)
        monkeypatch.setattr(summary, '_cache', lambda name, lid: {'sun': sun} if name == 'sun_report' else None)
        return summary._event_blocks(HOME, 'fr', now, None)[0]

    @pytest.mark.parametrize(
        'peak, listed',
        [
            ('2026-12-09T12:00:00+01:00', True),  # local noon opens tonight's span
            ('2026-12-10T03:30:00+01:00', True),  # inside the night
            ('2026-12-10T11:59:00+01:00', True),  # the next morning, still nearer tonight
            ('2026-12-10T12:00:00+01:00', False),  # tomorrow night's
            ('2026-12-09T11:00:00+01:00', False),  # last night's
        ],
    )
    def test_a_shower_belongs_to_the_night_nearest_its_maximum(self, monkeypatch, peak, listed):
        """A shower is tonight's when its maximum falls between local noon today and noon tomorrow."""
        upcoming = [{'event_type': 'Meteor Shower', 'title': 'Geminides', 'peak_time': peak}]
        events = self._day_level_events(monkeypatch, _caches()['sun_report']['sun'], upcoming=upcoming)
        assert [e['at'] for e in events] == (['2026-12-09T18:41:00+01:00'] if listed else [])

    @pytest.mark.parametrize('hour_utc, day', [(20, 9), (4, 10)])
    def test_day_level_events_stay_listed_all_night(self, monkeypatch, hour_utc, day):
        """Long past dusk (21:00, then 05:00 the next morning) tonight's shower is still listed, at dusk."""
        now = datetime(2026, 12, day, hour_utc, 0, tzinfo=UTC)
        events = self._day_level_events(monkeypatch, _caches()['sun_report']['sun'], now)
        assert [e['title'] for e in events] == ['Geminides', 'Comete']
        assert {e['at'] for e in events} == {'2026-12-09T18:41:00+01:00'}

    def test_day_level_events_are_sent_at_astronomical_dusk(self, monkeypatch):
        """Tonight's meteor shower or comet is sent at astronomical dusk, not at its maximum or date marker."""
        events = self._day_level_events(monkeypatch, _caches()['sun_report']['sun'])
        assert [e['title'] for e in events] == ['Geminides', 'Comete']
        assert all(e['t'] == '18:41' and e['at'] == '2026-12-09T18:41:00+01:00' for e in events)
        assert [e['kind'] for e in events] == ['meteor_shower', 'comet_appearance']

    def test_day_level_events_fall_back_to_a_shallower_dusk(self, monkeypatch):
        """Without astronomical dusk (summer at high latitude) the nautical dusk is used, then the sunset."""
        sun = dict(_caches()['sun_report']['sun'], astronomical_dusk=None)
        assert {e['t'] for e in self._day_level_events(monkeypatch, sun)} == {'18:05'}
        sun['nautical_dusk'] = None
        assert {e['t'] for e in self._day_level_events(monkeypatch, sun)} == {'16:55'}

    def test_day_level_events_are_skipped_without_any_dusk(self, monkeypatch):
        """With no dusk at all (no sun report, or a Sun that never sets) a day-level event is not sent."""
        sun = {'astronomical_dusk': None, 'nautical_dusk': None, 'sunset': None}
        assert self._day_level_events(monkeypatch, sun) == []


def _forecast_rows(first_local, hours):
    """``weather_forecast`` hourly rows, one per hour from ``first_local`` (Paris)."""
    rows = []
    for hour in range(hours):
        when = first_local + timedelta(hours=hour)
        rows.append(
            {
                'date': when.strftime('%Y-%m-%dT%H:%M:%S%z'),
                'cloud_cover': 10.4 + hour,
                'temperature_2m': 4.46 - hour,
                'dew_point_2m': 2.14,
                'precipitation_probability': 9.6,
                'wind_speed_10m': 8.04,
                'is_day': 0.0,
            }
        )
    return rows


class TestWeather:
    def test_rows_start_with_the_hour_running_now(self, caches):
        """Eight rows from the hour running now (21:00 at 21:30), the earlier hours left out."""
        caches['home']['weather_forecast'] = {'hourly': _forecast_rows(datetime(2026, 12, 9, 19, 0, tzinfo=PARIS), 12)}
        rows = summary._weather_block('home', PARIS, NOW)
        assert [row['t'] for row in rows] == ['21:00', '22:00', '23:00', '00:00', '01:00', '02:00', '03:00', '04:00']
        assert rows[0] == {
            'clouds_pct': 12,
            'temp_c': 2.5,
            'dew_point_c': 2.1,
            'precip_pct': 10,
            'wind_kmh': 8.0,
            'night': True,
            't': '21:00',
        }

    def test_night_is_between_astronomical_dusk_and_dawn(self, caches):
        """In the afternoon the rows before the 18:41 dusk are day, the later ones night."""
        caches['home']['weather_forecast'] = {'hourly': _forecast_rows(datetime(2026, 12, 9, 16, 0, tzinfo=PARIS), 12)}
        rows = summary._weather_block('home', PARIS, datetime(2026, 12, 9, 16, 10, tzinfo=UTC))
        assert [(row['t'], row['night']) for row in rows[:4]] == [
            ('17:00', False),
            ('18:00', False),
            ('19:00', True),
            ('20:00', True),
        ]

    def test_without_a_sun_report_the_forecast_day_flag_decides(self, caches):
        """No twilight times: a row is night when the forecast says it is not day."""
        rows = _forecast_rows(datetime(2026, 12, 9, 21, 0, tzinfo=PARIS), 3)
        rows[1]['is_day'] = 1.0
        rows[2]['is_day'] = None
        caches['home']['weather_forecast'] = {'hourly': rows}
        caches['home']['sun_report'] = {}
        assert [row['night'] for row in summary._weather_block('home', PARIS, NOW)] == [True, False, False]

    def test_a_stale_or_missing_forecast_gives_no_rows(self, caches):
        """No row for the hour running now (a days-old cache), or no cache at all: an empty list."""
        caches['home']['weather_forecast'] = {'hourly': _forecast_rows(datetime(2026, 12, 9, 19, 0, tzinfo=PARIS), 12)}
        assert summary._weather_block('home', PARIS, NOW + timedelta(days=2)) == []
        caches['home']['weather_forecast'] = None
        assert summary._weather_block('home', PARIS, NOW) == []

    def test_missing_values_are_null(self, caches):
        """A variable the forecast lacks is null, never 0."""
        caches['home']['weather_forecast'] = {'hourly': [{'date': '2026-12-09T21:00:00+0100'}]}
        row = summary._weather_block('home', PARIS, NOW)[0]
        assert {
            key: row[key] for key in ('clouds_pct', 'temp_c', 'dew_point_c', 'precip_pct', 'wind_kmh')
        } == dict.fromkeys(('clouds_pct', 'temp_c', 'dew_point_c', 'precip_pct', 'wind_kmh'))


def _planner_nights(first_day, count=7):
    return [
        {
            'date': (first_day + timedelta(days=i)).isoformat(),
            'dark_hours': {'strict': 4.83 - i, 'practical': 5.0, 'illumination': 0.0},
            'moon': {'max_altitude': 40.0, 'illumination_percent': 57.1 + i},
            'astrophoto_score': 80,
            'astronomical_night_hours': 11.5,
        }
        for i in range(count)
    ]


class TestNights:
    def test_the_nights_after_tonight(self, caches):
        """Tonight (the 9th) is left out; each later night carries its darkness and a translated day."""
        caches['home']['moon_planner'] = {'next_7_nights': _planner_nights(datetime(2026, 12, 9).date())}
        nights = summary._nights_block('home', PARIS, NOW, summary._translator('fr'))
        assert [night['date'] for night in nights] == [f'2026-12-{day}' for day in range(10, 16)]
        assert nights[0] == {'date': '2026-12-10', 'day': 'jeu. 10', 'dark_score': 80, 'dark_h': 3.8, 'moon_pct': 58}
        assert summary._nights_block('home', PARIS, NOW, summary._translator('en'))[0]['day'] == 'Thu 10'

    def test_after_midnight_tonight_is_still_the_night_running(self, caches):
        """At 01:00 on the 10th the night running is the 9th's: the list starts with the 10th."""
        caches['home']['moon_planner'] = {'next_7_nights': _planner_nights(datetime(2026, 12, 9).date())}
        nights = summary._nights_block(
            'home', PARIS, datetime(2026, 12, 10, 0, 0, tzinfo=UTC), summary._translator('en')
        )
        assert nights[0]['date'] == '2026-12-10'

    def test_bad_entries_and_a_missing_planner(self, caches):
        """Entries without a valid date are skipped; no planner cache gives an empty list."""
        caches['home']['moon_planner'] = {'next_7_nights': ['x', {'date': 'soon'}, {'date': '2026-12-11'}]}
        nights = summary._nights_block('home', PARIS, NOW, summary._translator('en'))
        assert nights == [{'date': '2026-12-11', 'day': 'Fri 11', 'dark_score': None, 'dark_h': None, 'moon_pct': None}]
        caches['home']['moon_planner'] = None
        assert summary._nights_block('home', PARIS, NOW, summary._translator('en')) == []


def _dso(name, object_type, constellation='UMa', magnitude=9.94, max_alt=79.8, best='23:40'):
    return {
        'preferred_name': name,
        'object_type': object_type,
        'constellation': constellation,
        'magnitude': magnitude,
        'astro_score': 0.9,
        'observation': {'max_altitude': max_alt, 'max_altitude_time': best},
    }


class TestTargets:
    @pytest.fixture
    def results(self, monkeypatch):
        data = {
            'metadata': {'night_start': '2026-12-09T18:03:00+01:00', 'night_end': '2026-12-10T06:53:00+01:00'},
            'deep_sky': [
                _dso('NGC 3587', 'Planetary Nebula'),
                'garbage',
                _dso('M 42', 'HII Ionized region', constellation='Ori', magnitude=None, best=None),
                _dso('Sh2-1', 'Mystery blob', constellation='', max_alt=None),
                _dso('NGC 1', 'Galaxy'),
            ],
        }
        monkeypatch.setattr('skytonight.skytonight_storage.get_dso_results_file', lambda location_id: 'dso.json')
        monkeypatch.setattr('utils.json_file_cache.load_shared_json', lambda path, default=None: data)
        return data

    def test_the_best_three_in_the_web_order(self, results):
        """The first three valid rows of the AstroScore-sorted results, translated."""
        targets = summary._targets_block('home', PARIS, NOW, summary._translator('fr'))
        assert [target['name'] for target in targets] == ['NGC 3587', 'M 42', 'Sh2-1']
        assert targets[0] == {
            'name': 'NGC 3587',
            'type': 'planetary_nebula',
            'type_label': 'Nébuleuse planétaire',
            'constellation': 'Grande Ourse',
            'magnitude': 9.9,
            'max_alt': 80,
            'best_time': '23:40',
        }
        assert targets[1]['type'] == 'nebula'
        assert targets[1]['constellation'] == 'Orion'
        assert targets[1]['magnitude'] is None and targets[1]['best_time'] is None

    def test_an_unknown_type_keeps_its_name(self, results):
        """A type with no picture class is ``other``, its label the catalogue's own text."""
        target = summary._targets_block('home', PARIS, NOW, summary._translator('fr'))[2]
        assert (target['type'], target['type_label'], target['constellation'], target['max_alt']) == (
            'other',
            'Mystery blob',
            None,
            None,
        )

    def test_results_of_a_night_already_over_are_not_sent(self, results):
        """A calculation of an earlier night (a server off for days) gives no targets."""
        assert summary._targets_block('home', PARIS, NOW + timedelta(days=1), summary._translator('en')) == []

    def test_no_results(self, monkeypatch):
        """No SkyTonight run yet, or results that cannot be read: an empty list."""
        monkeypatch.setattr('skytonight.skytonight_storage.get_dso_results_file', lambda location_id: 'dso.json')
        monkeypatch.setattr('utils.json_file_cache.load_shared_json', lambda path, default=None: default)
        assert summary._targets_block('home', PARIS, NOW, summary._translator('en')) == []

        def broken(path, default=None):
            raise OSError('disk')

        monkeypatch.setattr('utils.json_file_cache.load_shared_json', broken)
        assert summary._targets_block('home', PARIS, NOW, summary._translator('en')) == []

    @pytest.mark.parametrize(
        'object_type, kind',
        [
            ('Galaxy', 'galaxy'),
            ('Spiral Galaxy', 'galaxy'),
            ('Galaxy Pair', 'galaxy_group'),
            ('Galaxy Cluster', 'galaxy_group'),
            ('Planetary Nebula', 'planetary_nebula'),
            ('Preplanetary Nebula', 'planetary_nebula'),
            ('Emission Nebula', 'nebula'),
            ('Reflection Nebula', 'nebula'),
            ('HII Ionized region', 'nebula'),
            ('Wolf-Rayet Nebula', 'nebula'),
            ('Dark Nebula', 'dark_nebula'),
            ('Molecular Cloud', 'dark_nebula'),
            ('Supernova remnant', 'supernova_remnant'),
            ('Open Cluster', 'open_cluster'),
            ('Association of stars', 'open_cluster'),
            ('Star Cloud', 'open_cluster'),
            ('Globular Cluster', 'globular_cluster'),
            ('Star cluster + Nebula', 'cluster_nebula'),
            ('Cluster+Nebulosity', 'cluster_nebula'),
            ('Double star', 'star'),
            ('Variable Star', 'star'),
            ('Supernova', 'star'),
            ('Nova', 'star'),
            ('Cataclysmic Variable', 'star'),
            ('Unclassified Transient', 'other'),
            ('Object of other/unknown type', 'other'),
            (None, 'other'),
        ],
    )
    def test_picture_classes(self, object_type, kind):
        """Each SkyTonight object type maps to one documented picture class."""
        assert summary.target_type(object_type) == kind


def _planet(key, transit, visible=True):
    return {
        'id': key,
        'magnitude': -2.31,
        'rise': '2026-12-09T15:00:00Z',
        'transit': transit,
        'set': '2026-12-10T05:00:00Z',
        'best_time': transit,
        'max_altitude_deg': 58.66,
        'visible': visible,
    }


class TestPlanets:
    def test_visible_planets_by_transit(self, caches):
        """Planets above 10 deg in the night, ordered by transit across midnight, names translated."""
        caches['home']['planets_tonight'] = {
            'night': {'start': '2026-12-09T16:26:00Z', 'end': '2026-12-10T06:30:00Z'},
            'planets': [
                _planet('jupiter', '2026-12-10T03:43:00Z'),
                _planet('mercury', '2026-12-09T11:00:00Z', visible=False),
                _planet('saturn', '2026-12-09T18:20:00Z'),
                'garbage',
                _planet('neptune', None),
            ],
        }
        planets = summary._planets_block('home', PARIS, NOW, summary._translator('fr'))
        assert [planet['key'] for planet in planets] == ['saturn', 'jupiter', 'neptune']
        assert planets[0]['name'] == 'Saturne'
        assert planets[1] == {
            'name': 'Jupiter',
            'key': 'jupiter',
            'rise': '16:00',
            'transit': '04:43',
            'set': '06:00',
            'best_time': '04:43',
            'max_alt': 59,
            'magnitude': -2.3,
        }
        assert planets[2]['transit'] is None

    def test_a_night_over_or_no_cache_gives_no_planets(self, caches):
        """The cached night already ended (before the hourly refresh), or no cache: an empty list."""
        caches['home']['planets_tonight'] = {
            'night': {'start': '2026-12-08T16:26:00Z', 'end': '2026-12-09T06:30:00Z'},
            'planets': [_planet('jupiter', '2026-12-09T03:43:00Z')],
        }
        assert summary._planets_block('home', PARIS, NOW, summary._translator('en')) == []
        caches['home']['planets_tonight'] = {'night': None, 'planets': []}
        assert summary._planets_block('home', PARIS, NOW, summary._translator('en')) == []
        caches['home']['planets_tonight'] = None
        assert summary._planets_block('home', PARIS, NOW, summary._translator('en')) == []


class TestMoonPhases:
    def test_waxing_and_next_phases(self, caches):
        """Before full Moon it waxes; the next new and full Moons come as local dates with a translated day."""
        caches['home']['moon_report']['moon'].update(
            {'next_full_moon': '2026-12-24T02:28+01:00', 'next_new_moon': '2027-01-07T21:25+01:00'}
        )
        moon = summary._night_block('home', PARIS, summary._translator('fr'))['moon']
        assert moon['waxing'] is True
        assert moon['next_full'] == {'date': '2026-12-24', 'day': 'jeu. 24'}
        assert moon['next_new'] == {'date': '2027-01-07', 'day': 'jeu. 7'}

    def test_waning_after_full_moon(self, caches):
        """Once full, the next new Moon comes first: the Moon wanes."""
        caches['home']['moon_report']['moon'].update(
            {'next_full_moon': '2027-01-22T10:00+01:00', 'next_new_moon': '2027-01-07T21:25+01:00'}
        )
        assert summary._night_block('home', PARIS, summary._translator('en'))['moon']['waxing'] is False

    def test_unknown_phases_are_null(self, caches):
        """Without the phase dates the direction and the dates are null."""
        moon = summary._night_block('home', PARIS, summary._translator('en'))['moon']
        assert (moon['waxing'], moon['next_new'], moon['next_full']) == (None, None, None)


class TestUpcoming:
    @staticmethod
    def _run(monkeypatch, upcoming, manager=None):
        class FakeAggregator:
            def __init__(self, lat, lon, tz, language):
                pass

            def aggregate_all_events(self, **_caches):
                return {'upcoming_events': upcoming}

        monkeypatch.setattr('utils.events_aggregator.EventsAggregator', FakeAggregator)
        sun = _caches()['sun_report']
        monkeypatch.setattr(summary, '_cache', lambda name, lid: sun if name == 'sun_report' else None)
        return summary._event_blocks(HOME, 'fr', NOW, manager or summary._translator('fr'))

    def test_notable_events_after_tonight(self, monkeypatch):
        """Medium and above, after 06:00, within 60 days, soonest first, at most three, translated day."""
        events, upcoming = self._run(
            monkeypatch,
            [
                {
                    'event_type': 'ISS Pass',
                    'title': 'ISS',
                    'peak_time': '2026-12-09T22:42:00+01:00',
                    'importance': 'high',
                },
                {
                    'event_type': 'Solstice',
                    'title': "Solstice d'hiver",
                    'peak_time': '2026-12-21T21:50:00+01:00',
                    'importance': 'high',
                },
                {
                    'event_type': 'Moon Phase',
                    'title': 'Pleine Lune',
                    'peak_time': '2026-12-24T02:28:00+01:00',
                    'importance': 'medium',
                },
                {
                    'event_type': 'Planetary Conjunction',
                    'title': 'Faible',
                    'peak_time': '2026-12-12T20:00:00+01:00',
                    'importance': 'low',
                },
                {
                    'event_type': 'Lunar Eclipse',
                    'title': 'Eclipse',
                    'peak_time': '2027-03-03T12:00:00+01:00',
                    'importance': 'critical',
                },
                {
                    'event_type': 'Moon Conjunction',
                    'title': 'Lune-Jupiter',
                    'peak_time': '2026-12-27T17:01:00+01:00',
                    'importance': 'medium',
                },
                {
                    'event_type': 'Aurora',
                    'title': 'Aurore',
                    'peak_time': '2026-12-30T22:00:00+01:00',
                    'importance': 'high',
                },
            ],
        )
        assert [event['kind'] for event in events] == ['iss_pass']
        assert upcoming == [
            {
                'date': '2026-12-21',
                'day': 'lun. 21',
                't': '21:50',
                'kind': 'solstice',
                'title': "Solstice d'hiver",
                'importance': 'high',
            },
            {
                'date': '2026-12-24',
                'day': 'jeu. 24',
                't': '02:28',
                'kind': 'moon_phase',
                'title': 'Pleine Lune',
                'importance': 'medium',
            },
            {
                'date': '2026-12-27',
                'day': 'dim. 27',
                't': '17:01',
                'kind': 'moon_conjunction',
                'title': 'Lune-Jupiter',
                'importance': 'medium',
            },
        ]

    def test_station_passes_are_no_countdown_but_transits_are(self, monkeypatch):
        """Later ISS/CSS passes are left out (one almost every night); a transit of the Sun is kept."""
        _events, upcoming = self._run(
            monkeypatch,
            [
                {
                    'event_type': 'CSS Pass',
                    'title': 'CSS',
                    'peak_time': '2026-12-11T18:24:00+01:00',
                    'importance': 'medium',
                },
                {
                    'event_type': 'ISS Solar Transit',
                    'title': 'Transit',
                    'peak_time': '2026-12-12T13:00:00+01:00',
                    'importance': 'critical',
                },
            ],
        )
        assert [event['kind'] for event in upcoming] == ['iss_solar_transit']

    def test_night_long_events(self, monkeypatch):
        """Tonight's shower stays in ``events`` only; a later comet comes as a date with no time of day."""
        events, upcoming = self._run(
            monkeypatch,
            [
                {
                    'event_type': 'Meteor Shower',
                    'title': 'Geminides',
                    'peak_time': '2026-12-10T08:00:00+01:00',
                    'importance': 'high',
                },
                {
                    'event_type': 'Comet Appearance',
                    'title': 'Comete',
                    'peak_time': '2026-12-20T13:00:00+01:00',
                    'importance': 'medium',
                },
                {
                    'event_type': 'Meteor Shower',
                    'title': 'Ursides',
                    'peak_time': '2026-12-22T15:00:00+01:00',
                    'importance': 'medium',
                },
            ],
        )
        assert [event['title'] for event in events] == ['Geminides']
        assert [(event['title'], event['date'], event['t']) for event in upcoming] == [
            ('Comete', '2026-12-20', None),
            ('Ursides', '2026-12-22', '15:00'),
        ]

    def test_events_without_a_time_are_skipped(self, monkeypatch):
        """An event with neither peak nor start time is in no list."""
        assert self._run(monkeypatch, [{'event_type': 'Solstice', 'title': 'x', 'importance': 'high'}]) == ([], [])

    def test_without_a_translator_upcoming_stays_empty(self, monkeypatch):
        """The ``day`` texts need translations: without them no upcoming entry is built."""

        class FakeAggregator:
            def __init__(self, lat, lon, tz, language):
                pass

            def aggregate_all_events(self, **_caches):
                return {
                    'upcoming_events': [
                        {
                            'event_type': 'Solstice',
                            'title': 's',
                            'peak_time': '2026-12-21T21:50:00+01:00',
                            'importance': 'high',
                        }
                    ]
                }

        monkeypatch.setattr('utils.events_aggregator.EventsAggregator', FakeAggregator)
        monkeypatch.setattr(summary, '_cache', lambda name, lid: None)
        assert summary._event_blocks(HOME, 'fr', NOW, None) == ([], [])


class TestNewBlocksInTheSummary:
    def test_every_new_block_is_sent(self, caches):
        """The summary carries weather, nights, targets, planets and upcoming, empty when their caches are."""
        result = summary.build_summary(CONFIG, _user(), _device(), 300, now=NOW)
        for key in ('weather', 'nights', 'targets', 'planets', 'upcoming'):
            assert isinstance(result[key], list)
        assert result['weather'][0]['t'] == '21:00'
        assert result['display']['carousel'] is None

    def test_carousel_moves_the_etag(self, caches):
        """Turning the page carousel on changes the summary's ETag."""
        off = summary.build_summary(CONFIG, _user(), _device(), 300, now=NOW)
        device = {**_device(), 'display': {'brightness_pct': 80, 'carousel': {'interval_s': 20}}}
        on = summary.build_summary(CONFIG, _user(), device, 300, now=NOW)
        assert on['display']['carousel'] == {'interval_s': 20}
        assert summary.etag(on) != summary.etag(off)

    @pytest.mark.parametrize('language', ['en', 'fr', 'es', 'de', 'it', 'pt', 'ca'])
    def test_weekday_names_exist_in_every_language(self, language):
        """The seven short weekday names are translated in every supported language."""
        manager = summary._translator(language)
        names = [manager.t(key) for key in summary.WEEKDAY_KEYS]
        assert all(name and not name.startswith('myastrodisplay.') for name in names)
        assert len(set(names)) == 7
