"""The summary a MyAstroDisplay screen polls (connectors/myastrodisplay_summary.py)."""

import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

from connectors import myastrodisplay_summary as summary
from connectors.myastrodisplay_connector import MIN_POLL_INTERVAL_S, MyAstroDisplayConnector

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
    monkeypatch.setattr(summary, '_events_block', lambda location, language, now: [])
    monkeypatch.setattr(summary, '_plan_block', lambda user_id, username, config: None)
    return data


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
        assert result['night']['moon'] == {'phase_pct': 61, 'rise': '12:10', 'set': '23:58'}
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
        }
        dimmed = {
            'brightness_pct': 60,
            'dim': {'start': '23:00', 'end': '06:30', 'brightness_pct': 15},
            'rotation': 180,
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

    def test_the_running_plan_wins_and_the_others_are_counted(self, monkeypatch):
        """With two plans tonight the running one is shown, the other counted in ``others``."""
        plan = self._block(
            monkeypatch, {'c1': self._payload(inside_night=False), 'c2': self._payload(inside_night=True)}
        )
        assert (plan['state'], plan['others']) == ('in_progress', 1)

    def test_no_plan_tonight(self, monkeypatch):
        """A plan that is not tonight's (state other than current) gives no block."""
        assert self._block(monkeypatch, {'c1': {**self._payload(inside_night=False), 'state': 'past'}}) is None

    def test_start_falls_back_to_the_night_start(self):
        """Without target times, the start is the plan's night start."""
        payload = {'plan': {'entries': [{'id': 'e1'}], 'night_start': '2026-12-09T18:41:00+00:00'}}
        assert summary._plan_start(payload) == '2026-12-09T18:41:00+00:00'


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
        events = summary._events_block(HOME, 'fr', NOW)
        assert [e['kind'] for e in events] == ['iss_pass', 'aurora']
        assert events[0]['t'] == '22:42'
        assert events[0]['alert_min'] == 10
        assert events[1]['alert_min'] is None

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
        return summary._events_block(HOME, 'fr', now)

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


class TestConnectorSettings:
    def test_defaults(self):
        """Off by default, 3 screens per user, a poll every 5 minutes."""
        connector = MyAstroDisplayConnector({})
        assert connector.is_enabled() is False
        assert connector.settings() == {'poll_interval_s': 300, 'max_devices_per_user': 3}

    def test_values_are_clamped(self):
        """A stored value out of bounds is clamped, never trusted."""
        connector = MyAstroDisplayConnector({'enabled': True, 'poll_interval_s': 5, 'max_devices_per_user': 99})
        assert connector.is_enabled() is True
        assert connector.settings() == {'poll_interval_s': MIN_POLL_INTERVAL_S, 'max_devices_per_user': 10}

    @pytest.mark.parametrize(
        'block, refused',
        [
            ({'poll_interval_s': 300, 'max_devices_per_user': 3}, False),
            ({'poll_interval_s': 30, 'max_devices_per_user': 3}, True),
            ({'poll_interval_s': 300, 'max_devices_per_user': 0}, True),
            ({'poll_interval_s': 300, 'max_devices_per_user': 11}, True),
        ],
    )
    def test_the_save_refuses_out_of_bounds_values(self, block, refused):
        """The admin's save is refused below a one-minute poll or outside 1-10 screens."""
        assert (MyAstroDisplayConnector.validate_config(block) is not None) is refused
