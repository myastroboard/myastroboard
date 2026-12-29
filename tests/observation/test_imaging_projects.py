"""Tests for observation/imaging_projects.py: storage, linking, derived progress and outlook."""

from datetime import date, timedelta

import pytest

from observation import imaging_projects
from utils.constants import MAX_IMAGING_PROJECTS

UID = 'aaaa1010-0000-4000-8000-000000000001'


def _create(**fields):
    payload = {'name': 'M 42', 'catalogue': 'Messier', 'goal_minutes': 600}
    payload.update(fields)
    return imaging_projects.create_project(UID, 'imager', payload)


# ---------------------------------------------------------------------------
# Payload cleaning
# ---------------------------------------------------------------------------


class TestCoercion:
    def test_filter_goals_keep_named_positive_unique_rows(self):
        """Rows without a name or a positive goal go; a filter named twice keeps its first row."""
        goals = imaging_projects.coerce_filter_goals(
            [
                {'filter': ' Ha ', 'goal_minutes': 300, 'filter_id': 'f1'},
                {'filter': 'ha', 'goal_minutes': 100},
                {'filter': '', 'goal_minutes': 100},
                {'filter': 'OIII', 'goal_minutes': 0},
                {'filter': 'SII', 'goal_minutes': 'lots'},
                'not a row',
                {'filter': 'SII', 'goal_minutes': '120'},
            ]
        )
        assert goals == [
            {'filter': 'Ha', 'filter_id': 'f1', 'goal_minutes': 300.0},
            {'filter': 'SII', 'filter_id': None, 'goal_minutes': 120.0},
        ]
        assert imaging_projects.coerce_filter_goals('Ha') == []

    def test_filter_goals_are_capped(self):
        """No more than MAX_FILTER_GOALS rows are kept."""
        rows = [{'filter': f'F{index}', 'goal_minutes': 10} for index in range(20)]
        assert len(imaging_projects.coerce_filter_goals(rows)) == imaging_projects.MAX_FILTER_GOALS

    def test_a_goal_beyond_the_ceiling_is_refused(self):
        """A goal of more than GOAL_MAX_MINUTES is a typo, not a project."""
        assert imaging_projects.coerce_filter_goals([{'filter': 'L', 'goal_minutes': 10**9}]) == []
        with pytest.raises(imaging_projects.ProjectError):
            imaging_projects.build_project({'name': 'M 42', 'goal_minutes': True})

    @pytest.mark.parametrize(
        'value',
        [
            None,
            'x',
            {'ra_deg': 360, 'dec_deg': 0},
            {'ra_deg': 10, 'dec_deg': 91},
            {'ra_deg': 10, 'dec_deg': 0, 'rotation_deg': 180},
            {'ra_deg': 'a', 'dec_deg': 0},
            {'dec_deg': 0},
        ],
    )
    def test_unusable_framings_are_refused(self, value):
        assert imaging_projects.coerce_framing(value) is None

    def test_framing_is_rounded_and_stamped(self):
        framing = imaging_projects.coerce_framing(
            {'ra_deg': 83.822123456, 'dec_deg': -5.391234567, 'rotation_deg': 30.04, 'combination_id': 'c1'}
        )
        assert framing is not None
        assert (framing['ra_deg'], framing['dec_deg'], framing['rotation_deg']) == (83.82212, -5.39123, 30.0)
        assert framing['combination_id'] == 'c1'
        assert framing['saved_at']


# ---------------------------------------------------------------------------
# Create, update, delete
# ---------------------------------------------------------------------------


class TestStorage:
    def test_a_created_project_is_stored_active_with_its_identity(self):
        """A new project is in progress, with the target resolved and nothing logged yet."""
        project = _create(filter_goals=[{'filter': 'Ha', 'goal_minutes': 300}])
        stored = imaging_projects.get_project(UID, project['id'])
        assert stored == project
        assert project['status'] == 'active'
        assert project['goal_minutes'] == 600
        assert project['ra_deg'] is not None and project['dec_deg'] is not None
        assert project['completed_at'] is None
        assert project['framing'] is None

    def test_the_goal_defaults_to_the_sum_of_the_filter_goals(self):
        project = _create(
            goal_minutes=None,
            filter_goals=[{'filter': 'Ha', 'goal_minutes': 300}, {'filter': 'OIII', 'goal_minutes': 120}],
        )
        assert project['goal_minutes'] == 420

    @pytest.mark.parametrize(
        ('fields', 'code'),
        [
            ({'name': ''}, 'missing_name'),
            ({'goal_minutes': None}, 'invalid_goal'),
            ({'goal_minutes': -5}, 'invalid_goal'),
            ({'status': 'someday'}, 'invalid_status'),
        ],
    )
    def test_invalid_payloads_are_refused(self, fields, code):
        with pytest.raises(imaging_projects.ProjectError) as raised:
            _create(**fields)
        assert raised.value.code == code
        assert imaging_projects.load_user_projects(UID)['projects'] == []

    def test_a_moving_target_keeps_no_position(self):
        """A planet or a comet never gets a frozen position: it would go stale."""
        project = _create(name='Jupiter', catalogue='', type='Planet')
        assert project['moving'] is True
        assert project['ra_deg'] is None and project['dec_deg'] is None

    def test_the_number_of_projects_is_capped(self, monkeypatch):
        monkeypatch.setattr(imaging_projects, 'MAX_IMAGING_PROJECTS', 2)
        _create(name='M 1')
        _create(name='M 2')
        with pytest.raises(imaging_projects.ProjectError) as raised:
            _create(name='M 3')
        assert raised.value.code == 'too_many_projects'
        assert MAX_IMAGING_PROJECTS > 2

    def test_done_stamps_completion_and_reopening_clears_it(self):
        project = _create()
        done = imaging_projects.update_project(UID, project['id'], {'status': 'done'})
        assert done is not None and done['completed_at']
        reopened = imaging_projects.update_project(UID, project['id'], {'status': 'active'})
        assert reopened is not None and reopened['completed_at'] is None

    def test_update_changes_goals_combination_and_notes_only(self):
        """The target identity is frozen; goals, equipment and notes follow the PATCH."""
        project = _create()
        updated = imaging_projects.update_project(
            UID,
            project['id'],
            {
                'name': 'M 31',
                'filter_goals': [{'filter': 'L', 'goal_minutes': 90}],
                'goal_minutes': None,
                'combination_id': 'c1',
                'combination_name': 'Refractor',
                'notes': ' mosaic later ',
            },
        )
        assert updated is not None
        assert updated['name'] == 'M 42'
        assert updated['goal_minutes'] == 90
        assert (updated['combination_id'], updated['combination_name']) == ('c1', 'Refractor')
        assert updated['notes'] == 'mosaic later'

    def test_setting_the_same_status_keeps_the_completion_date(self):
        project = _create()
        done = imaging_projects.update_project(UID, project['id'], {'status': 'done'})
        again = imaging_projects.update_project(UID, project['id'], {'status': 'done'})
        assert again is not None and again['completed_at'] == done['completed_at']

    def test_the_combination_name_alone_can_be_changed(self):
        project = _create(combination_id='c1', combination_name='Refractor')
        updated = imaging_projects.update_project(UID, project['id'], {'combination_name': 'Refractor v2'})
        assert updated is not None
        assert (updated['combination_id'], updated['combination_name']) == ('c1', 'Refractor v2')

    def test_a_failed_save_is_reported_on_every_write(self, monkeypatch):
        project = _create()
        monkeypatch.setattr(imaging_projects, 'save_user_projects', lambda *args, **kwargs: False)
        for write in (
            lambda: _create(name='M 31'),
            lambda: imaging_projects.update_project(UID, project['id'], {'notes': 'x'}),
            lambda: imaging_projects.set_framing(UID, project['id'], None),
        ):
            with pytest.raises(imaging_projects.ProjectError) as raised:
                write()
            assert raised.value.code == 'save_failed'

    def test_an_invalid_document_is_not_saved(self):
        assert imaging_projects.save_user_projects(UID, {'projects': 'x'}) is False

    def test_update_of_an_unknown_project_returns_none(self):
        assert imaging_projects.update_project(UID, 'nope', {'notes': 'x'}) is None
        assert imaging_projects.set_framing(UID, 'nope', None) is None
        assert imaging_projects.delete_project(UID, 'nope') is False

    def test_framing_is_saved_then_cleared(self):
        project = _create()
        framing = imaging_projects.coerce_framing({'ra_deg': 83.8, 'dec_deg': -5.4, 'rotation_deg': 12})
        assert imaging_projects.set_framing(UID, project['id'], framing)['framing']['rotation_deg'] == 12
        assert imaging_projects.set_framing(UID, project['id'], None)['framing'] is None

    def test_planning_becomes_active_on_mark_active_only(self):
        """mark_active moves a project in preparation; any other status stays as it is."""
        planning = _create(status='planning')
        paused = _create(name='M 31', status='paused')
        imaging_projects.mark_active(UID, planning['id'])
        imaging_projects.mark_active(UID, paused['id'])
        assert imaging_projects.get_project(UID, planning['id'])['status'] == 'active'
        assert imaging_projects.get_project(UID, paused['id'])['status'] == 'paused'

    def test_several_projects_become_active_with_one_save(self, monkeypatch):
        projects = [_create(name=name, status='planning') for name in ('M 31', 'M 33', 'M 42')]
        saves = []
        save = imaging_projects.save_user_projects
        monkeypatch.setattr(imaging_projects, 'save_user_projects', lambda *args: saves.append(1) or save(*args))
        imaging_projects.mark_active(UID, projects[0]['id'], projects[2]['id'], 'unknown')
        imaging_projects.mark_active(UID)
        assert len(saves) == 1
        assert [imaging_projects.get_project(UID, project['id'])['status'] for project in projects] == [
            'active',
            'planning',
            'active',
        ]

    def test_delete_removes_the_project(self):
        project = _create()
        assert imaging_projects.delete_project(UID, project['id']) is True
        assert imaging_projects.get_project(UID, project['id']) is None

    def test_a_malformed_stored_document_reads_as_empty(self, monkeypatch):
        monkeypatch.setattr(imaging_projects.documents, 'get_document', lambda *args: ['not', 'a', 'dict'])
        assert imaging_projects.load_user_projects(UID)['projects'] == []

    def test_a_failing_store_reads_as_empty_and_refuses_to_save(self, monkeypatch):
        def broken(*args):
            raise RuntimeError('database locked')

        monkeypatch.setattr(imaging_projects.documents, 'get_document', broken)
        assert imaging_projects.load_user_projects(UID)['projects'] == []
        monkeypatch.setattr(imaging_projects.documents, 'put_document', broken)
        assert imaging_projects.save_user_projects(UID, {'projects': []}) is False

    @pytest.mark.parametrize(
        'data',
        [
            [],
            {'projects': 'x'},
            {'projects': ['x']},
            {'projects': [{'name': 'M 42', 'status': 'active', 'goal_minutes': 60}]},
            {'projects': [{'id': 'a', 'status': 'active', 'goal_minutes': 60}]},
            {'projects': [{'id': 'a', 'name': 'M 42', 'status': 'x', 'goal_minutes': 60}]},
            {'projects': [{'id': 'a', 'name': 'M 42', 'status': 'active', 'goal_minutes': 0}]},
            {
                'projects': [
                    {'id': 'a', 'name': 'M 42', 'status': 'active', 'goal_minutes': 60},
                    {'id': 'a', 'name': 'M 43', 'status': 'active', 'goal_minutes': 60},
                ]
            },
        ],
    )
    def test_validation_refuses_malformed_documents(self, data):
        assert imaging_projects.validate_projects_data(data)[0] is False


# ---------------------------------------------------------------------------
# Linking
# ---------------------------------------------------------------------------


def _project(project_id, status, created_at='2026-12-01', **fields):
    project = {'id': project_id, 'name': 'M 42', 'catalogue_group_id': '', 'status': status, 'created_at': created_at}
    project.update(fields)
    return project


class TestMatching:
    def test_the_newest_active_project_on_the_target_wins(self):
        projects = [
            _project('old', 'active', '2026-10-01'),
            _project('new', 'active', '2026-12-01'),
            _project('planned', 'planning', '2026-12-10'),
        ]
        assert imaging_projects.match_project(projects, {'name': 'm42'})['id'] == 'new'

    def test_a_project_in_preparation_collects_when_none_is_active(self):
        projects = [_project('planned', 'planning'), _project('paused', 'paused'), _project('done', 'done')]
        assert imaging_projects.match_project(projects, {'name': 'M 42'})['id'] == 'planned'

    def test_paused_done_and_abandoned_projects_never_collect(self):
        projects = [_project(status, status) for status in ('paused', 'done', 'abandoned')]
        assert imaging_projects.match_project(projects, {'name': 'M 42'}) is None

    def test_an_alias_of_the_target_matches(self):
        """'NGC 1976' is M 42: the entry's aliases meet the project's name."""
        projects = [_project('p', 'active')]
        entry = {'name': 'NGC 1976', 'catalogue_aliases': {'Messier': 'M 42'}}
        assert imaging_projects.match_project(projects, entry)['id'] == 'p'

    def test_another_target_or_an_unnamed_entry_matches_nothing(self):
        projects = [_project('p', 'active')]
        assert imaging_projects.match_project(projects, {'name': 'M 31'}) is None
        assert imaging_projects.match_project(projects, {'name': ''}) is None

    def test_the_linker_returns_ids(self):
        link = imaging_projects.project_linker([_project('p', 'active')])
        assert link({'name': 'M42'}) == 'p'
        assert link({'name': 'M 31'}) is None
        assert imaging_projects.linkable_ids([_project('p', 'done'), {'name': 'x'}]) == {'p'}


# ---------------------------------------------------------------------------
# Progress
# ---------------------------------------------------------------------------


class TestProgress:
    def test_progress_by_filter_and_unfiltered(self):
        """Breakdown rows count towards their filter goal; entries without one only to the total."""
        project = {
            'goal_minutes': 600,
            'filter_goals': [
                {'filter': 'Ha', 'filter_id': 'f1', 'goal_minutes': 300},
                {'filter': 'OIII', 'goal_minutes': 300},
            ],
        }
        logged = [
            (
                '2026-12-01',
                {
                    'integration_minutes': 150,
                    'frame_count': 30,
                    'filter_breakdown': [
                        {'filter': 'ha', 'frame_count': 20, 'sub_exposure_seconds': 300},
                        {'filter': 'SII', 'frame_count': 10, 'sub_exposure_seconds': 300},
                    ],
                },
            ),
            ('2026-12-03', {'frame_count': 12, 'sub_exposure_seconds': 300}),
            ('2026-12-03', {'integration_minutes': 0}),
        ]
        progress = imaging_projects.compute_progress(project, logged)

        assert progress['done_minutes'] == 210
        assert progress['remaining_minutes'] == 390
        assert progress['percent'] == 35.0
        assert progress['entry_count'] == 2
        assert progress['night_count'] == 2
        assert (progress['first_night'], progress['last_night']) == ('2026-12-01', '2026-12-03')
        assert progress['unfiltered_minutes'] == 60
        by_filter = {row['filter']: row for row in progress['filters']}
        assert by_filter['Ha']['done_minutes'] == 100
        assert by_filter['Ha']['remaining_minutes'] == 200
        assert by_filter['OIII']['done_minutes'] == 0
        # A filter logged without a goal is still reported, with no percentage
        assert by_filter['SII']['done_minutes'] == 50
        assert by_filter['SII']['percent'] is None

    def test_malformed_goals_and_undated_entries_are_tolerated(self):
        """A broken goal row is ignored; an entry without night date counts but adds no night."""
        project = {'goal_minutes': 60, 'filter_goals': ['junk', {'filter': 'Ha', 'goal_minutes': 60}]}
        logged = [
            ('', {'integration_minutes': 30}),
            ('2026-12-02', {'filter_breakdown': [{'filter': 'Ha', 'frame_count': 0}]}),
        ]
        progress = imaging_projects.compute_progress(project, logged)
        assert [row['filter'] for row in progress['filters']] == ['Ha']
        assert progress['done_minutes'] == 30
        assert progress['entry_count'] == 2 and progress['night_count'] == 1

    def test_percent_stops_at_one_hundred(self):
        progress = imaging_projects.compute_progress(
            {'goal_minutes': 60}, [('2026-12-01', {'integration_minutes': 90})]
        )
        assert progress['percent'] == 100.0
        assert progress['remaining_minutes'] == 0

    def test_nothing_logged(self):
        progress = imaging_projects.compute_progress({'goal_minutes': 60}, [])
        assert progress['done_minutes'] == 0
        assert progress['first_night'] is None and progress['last_night'] is None

    @staticmethod
    def _filters_by_slot(project, rows, equipment_filters=None):
        logged = [('2026-12-01', {'filter_breakdown': rows})]
        progress = imaging_projects.compute_progress(project, logged, equipment_filters)
        return {row['filter']: row['done_minutes'] for row in progress['filters']}

    def test_a_row_linked_to_the_goal_filter_counts_whatever_its_name(self):
        """The goal and the capture point to the same equipment filter, renamed since."""
        project = {'filter_goals': [{'filter': 'Ha', 'filter_id': 'f-ha', 'goal_minutes': 480}]}
        rows = [{'filter': 'Baader H-alpha 7nm', 'filter_id': 'f-ha', 'frame_count': 12, 'sub_exposure_seconds': 300}]
        assert self._filters_by_slot(project, rows) == {'Ha': 60.0}

    def test_a_linked_capture_counts_towards_the_goal_typed_by_hand(self):
        """A FITS import linked 'Ha' to the user's H-alpha filter; the goal says just 'Ha'."""
        project = {'filter_goals': [{'filter': 'Ha', 'goal_minutes': 480}, {'filter': 'OIII', 'goal_minutes': 480}]}
        rows = [{'filter': 'Baader H-alpha 7nm', 'filter_id': 'f-ha', 'frame_count': 12, 'sub_exposure_seconds': 300}]
        equipment = {'f-ha': {'id': 'f-ha', 'name': 'Baader H-alpha 7nm', 'filter_type': 'H-Alpha'}}
        assert self._filters_by_slot(project, rows, equipment) == {'Ha': 60.0, 'OIII': 0.0}

    def test_a_type_shared_by_several_goals_picks_none_of_them(self):
        """R, G and B goals are all broadband colour: an 'RGB' capture keeps its own row."""
        project = {'filter_goals': [{'filter': name, 'goal_minutes': 60} for name in ('R', 'G', 'B')]}
        rows = [{'filter': 'Colour', 'filter_id': 'f-rgb', 'frame_count': 12, 'sub_exposure_seconds': 300}]
        equipment = {'f-rgb': {'id': 'f-rgb', 'filter_type': 'RGB'}}
        assert self._filters_by_slot(project, rows, equipment) == {'R': 0.0, 'G': 0.0, 'B': 0.0, 'Colour': 60.0}


# ---------------------------------------------------------------------------
# Tonight's filter advice
# ---------------------------------------------------------------------------


def _progress(*rows):
    return {
        'filters': [
            {'filter': name, 'filter_id': filter_id, 'remaining_minutes': left} for name, filter_id, left in rows
        ]
    }


class TestAdvice:
    def test_under_the_moon_h_alpha_comes_before_oiii(self):
        """Moonlight is strongest in the blue: H-alpha first, OIII last."""
        advice = imaging_projects.advised_filter(
            _progress(('OIII', None, 300), ('Ha', None, 100), ('L', None, 500)), 'moonlit', {}
        )
        assert advice == {'filter': 'Ha', 'reason': 'moon_line'}

    def test_under_the_moon_with_only_broadband_left_wait(self):
        advice = imaging_projects.advised_filter(_progress(('L', None, 300), ('R', None, 60)), 'moderate', {})
        assert advice == {'filter': None, 'reason': 'wait_dark'}

    def test_a_dark_sky_goes_to_the_broadband_filter_with_most_left(self):
        advice = imaging_projects.advised_filter(
            _progress(('Ha', None, 600), ('L', None, 100), ('G', None, 200)), 'dark', {}
        )
        assert advice == {'filter': 'G', 'reason': 'dark_broadband'}

    def test_without_a_broadband_filter_the_most_remaining_comes_first(self):
        advice = imaging_projects.advised_filter(_progress(('Ha', None, 100), ('OIII', None, 200)), 'partial', {})
        assert advice == {'filter': 'OIII', 'reason': 'most_remaining'}

    def test_the_equipment_filter_type_wins_over_the_name(self):
        """A filter named "Antlia 3nm" is only known as H-alpha through its equipment type."""
        equipment = {'f1': {'filter_type': 'H-Alpha'}, 'f2': {'filter_type': 'OIII'}}
        advice = imaging_projects.advised_filter(
            _progress(('Antlia 3nm', 'f1', 100), ('Antlia O3', 'f2', 300)), 'moonlit', equipment
        )
        assert advice == {'filter': 'Antlia 3nm', 'reason': 'moon_line'}

    def test_no_advice_when_every_goal_is_reached_or_there_is_none(self):
        assert imaging_projects.advised_filter(_progress(('Ha', None, 0)), 'dark', {}) is None
        assert imaging_projects.advised_filter({'filters': []}, 'dark', {}) is None


# ---------------------------------------------------------------------------
# Season outlook
# ---------------------------------------------------------------------------


class TestOutlook:
    @pytest.fixture
    def fake_sky(self, monkeypatch):
        """A sky where each project's observable hours are given per week, no ephemeris."""
        hours_by_week: dict[float, list[float]] = {}

        def context(location, night_date):
            return {'week': (night_date - date(2026, 12, 16)).days // 7, 'moon_illumination_pct': 50.0}

        def sample(context, ra_deg, dec_deg, alt_min, alt_max, horizon):
            hours = hours_by_week[ra_deg][context['week']]
            return {
                'observable_hours': hours,
                'moonless_observable_hours': hours / 2,
                'max_altitude': 50.0,
                'transit_local_time': '23:00',
            }

        calendar = imaging_projects.visibility_calendar
        monkeypatch.setattr(calendar, 'night_context_for', context)
        monkeypatch.setattr(calendar, 'sample_target_in_context', sample)
        monkeypatch.setattr(calendar, 'observing_constraints', lambda: (20.0, 90.0))
        monkeypatch.setattr(calendar, 'location_geometry', lambda location: (45.0, 2.0, 'UTC', []))
        monkeypatch.setattr(calendar, 'context_dark_hours', lambda context: (10.0, 4.0))
        return hours_by_week

    def test_tonight_next_window_and_season_end(self, fake_sky):
        fake_sky[10.0] = [5.0, 4.0, 3.0, 0.5, 0.0, 0.0]  # up now, gone in week 3
        fake_sky[20.0] = [0.0, 0.2, 2.0, 2.0, 2.0, 2.0]  # rises in week 2, up past the horizon
        fake_sky[30.0] = [0.0] * 6  # never up
        projects = [
            {'ra_deg': 10.0, 'dec_deg': 0.0},
            {'ra_deg': 20.0, 'dec_deg': 0.0},
            {'ra_deg': 30.0, 'dec_deg': 0.0},
        ]
        projects.append({'moving': True, 'ra_deg': None, 'dec_deg': None})

        rows, night = imaging_projects.season_outlook(projects, {'id': 'loc'}, date(2026, 12, 16), weeks=6)

        assert night == {'moon_level': 'partial', 'moon_illumination_pct': 50.0, 'dark_hours': 10.0}
        assert rows[0]['tonight_hours'] == 5.0
        assert rows[0]['next_window'] == '2026-12-16'
        assert rows[0]['season_end'] == (date(2026, 12, 16) + timedelta(weeks=3)).isoformat()
        assert rows[0]['weeks_left'] == 3
        assert rows[1]['tonight_hours'] == 0.0
        assert rows[1]['next_window'] == (date(2026, 12, 16) + timedelta(weeks=2)).isoformat()
        assert rows[1]['season_end'] is None
        assert rows[2]['next_window'] is None
        assert rows[3]['tonight_hours'] is None and rows[3]['next_window'] is None

    def test_a_failed_night_is_skipped(self, fake_sky, monkeypatch):
        """One night the ephemeris cannot compute leaves the others usable."""
        fake_sky[10.0] = [5.0, 5.0, 0.0]
        context = imaging_projects.visibility_calendar.night_context_for

        def flaky(location, night_date):
            if night_date == date(2026, 12, 23):
                raise RuntimeError('IERS table unavailable')
            return context(location, night_date)

        monkeypatch.setattr(imaging_projects.visibility_calendar, 'night_context_for', flaky)
        rows, _night = imaging_projects.season_outlook(
            [{'ra_deg': 10.0, 'dec_deg': 0.0}], {'id': 'loc'}, date(2026, 12, 16), weeks=3
        )
        assert rows[0]['next_window'] == '2026-12-16'
        assert rows[0]['season_end'] == '2026-12-30'


class TestOddValues:
    """Names and durations of a project stay usable, whatever was sent or stored."""

    def test_aliases_are_texts(self):
        project = _create(catalogue_aliases={'Messier': 'M 42', 'OpenNGC': ['NGC 1976']})
        assert project['catalogue_aliases'] == {'Messier': 'M 42'}

    @pytest.mark.parametrize('goal', [10**400, float('inf'), 'nan'])
    def test_a_goal_that_is_no_duration_is_ignored(self, goal):
        assert imaging_projects._coerce_minutes(goal) is None

    def test_impossible_durations_count_for_nothing(self):
        assert imaging_projects._entry_minutes({'integration_minutes': 1e300}) == 0.0
        assert imaging_projects._row_minutes({'frame_count': 'inf', 'sub_exposure_seconds': 60}) == 0.0
