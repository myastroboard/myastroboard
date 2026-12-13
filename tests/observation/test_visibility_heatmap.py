"""Tests for the year visibility heatmap (observation/visibility_heatmap.py)."""

from datetime import date

import pytest

from observation import visibility_calendar, visibility_heatmap
from skytonight.skytonight_models import SkyTonightCoordinates, SkyTonightTarget

_PARIS = {
    'id': 'loc-paris',
    'name': 'Paris',
    'latitude': 48.8566,
    'longitude': 2.3522,
    'elevation': 35,
    'timezone': 'Europe/Paris',
    'horizon_profile': [],
}
_START = date(2026, 12, 13)


def _row(target_id, ra_deg, dec_deg):
    return {'id': target_id, 'name': target_id.upper(), 'ra_deg': ra_deg, 'dec_deg': dec_deg}


def _target(target_id, ra_hours, dec_degrees, category='deep_sky', name=None, coordinates=True):
    return SkyTonightTarget(
        target_id=target_id,
        category=category,
        object_type='Galaxy',
        preferred_name=name or target_id,
        catalogue_names={'OpenNGC': name or target_id},
        coordinates=SkyTonightCoordinates(ra_hours=ra_hours, dec_degrees=dec_degrees) if coordinates else None,
    )


@pytest.fixture(autouse=True)
def _pinned_constraints(monkeypatch):
    """Pin the constraint config and start every test with empty caches."""
    monkeypatch.setattr(
        visibility_calendar,
        'load_config',
        lambda: {
            'skytonight': {
                'constraints': {'altitude_constraint_min': 30, 'altitude_constraint_max': 90, 'airmass_constraint': 0}
            }
        },
    )
    visibility_heatmap.clear_cache()
    yield
    visibility_heatmap.clear_cache()


class TestSampling:
    def test_one_night_per_week_from_the_start(self):
        """Columns are the start date then every seventh day."""
        nights = visibility_heatmap.sample_dates(date(2026, 1, 1), 3)
        assert nights == [date(2026, 1, 1), date(2026, 1, 8), date(2026, 1, 15)]

    def test_at_least_one_week(self):
        """A zero or negative week count still yields one column."""
        assert visibility_heatmap.sample_dates(_START, 0) == [_START]

    def test_full_moon_flags_one_column_per_lunation(self):
        """A Full Moon flags the column within half a week of it, and only that one."""
        nights = visibility_heatmap.sample_dates(date(2026, 12, 13), 4)  # 13, 20, 27 Dec, 3 Jan
        flags = visibility_heatmap.full_moon_flags(nights, [date(2026, 12, 24)])
        assert flags == [False, False, True, False]

    def test_full_moon_flag_window_edges(self):
        """Three days either side is inside the window, four is outside."""
        night = [date(2026, 12, 20)]
        assert visibility_heatmap.full_moon_flags(night, [date(2026, 12, 23)]) == [True]
        assert visibility_heatmap.full_moon_flags(night, [date(2026, 12, 17)]) == [True]
        assert visibility_heatmap.full_moon_flags(night, [date(2026, 12, 24)]) == [False]


class TestBuildHeatmap:
    def test_shape_and_physical_bounds(self):
        """One value per week and target; observable hours never exceed the dark hours."""
        result = visibility_heatmap.build_heatmap(
            [_row('dso-m31', 10.68, 41.27)], _PARIS, _START, [date(2026, 12, 24)], weeks=3
        )
        assert [week['date'] for week in result['weeks']] == ['2026-12-13', '2026-12-20', '2026-12-27']
        assert [week['full_moon'] for week in result['weeks']] == [False, False, True]
        row = result['rows'][0]
        assert row['id'] == 'dso-m31' and row['name'] == 'DSO-M31'
        assert len(row['hours']) == len(row['moonless_hours']) == 3
        for week, hours, moonless in zip(result['weeks'], row['hours'], row['moonless_hours'], strict=True):
            assert 0.0 <= moonless <= hours <= week['dark_hours']
            assert 0.0 <= week['moon_illumination_pct'] <= 100.0
        assert result['constraints'] == {'altitude_min': 30.0, 'altitude_max': 90.0}

    def test_winter_target_beats_a_never_rising_one(self):
        """M31 is well placed in December from Paris; a Dec -80 target never rises."""
        result = visibility_heatmap.build_heatmap(
            [_row('dso-m31', 10.68, 41.27), _row('dso-south', 90.0, -80.0)], _PARIS, _START, [], weeks=2
        )
        m31, south = result['rows']
        assert all(hours > 2.0 for hours in m31['hours'])
        assert south['hours'] == [0.0, 0.0]
        assert south['best_week'] is None
        assert m31['best_week'] in (0, 1)
        assert result['max_hours'] == max(m31['hours'])

    def test_horizon_profile_is_applied(self):
        """A wall of horizon removes every observable hour."""
        walled = dict(_PARIS, id='loc-walled', horizon_profile=[{'az': 0, 'alt': 89}, {'az': 359, 'alt': 89}])
        result = visibility_heatmap.build_heatmap([_row('dso-m31', 10.68, 41.27)], walled, _START, [], weeks=2)
        assert result['rows'][0]['hours'] == [0.0, 0.0]

    def test_targets_without_coordinates_are_skipped_and_rows_capped(self):
        """Rows need both coordinates, and at most MAX_TARGETS are computed."""
        targets = [{'id': 'nowhere', 'name': 'Nowhere', 'ra_deg': None, 'dec_deg': 10.0}]
        targets += [_row(f'dso-{index}', 10.0, 40.0) for index in range(visibility_heatmap.MAX_TARGETS + 5)]
        result = visibility_heatmap.build_heatmap(targets, _PARIS, _START, [], weeks=1)
        assert len(result['rows']) == visibility_heatmap.MAX_TARGETS - 1
        assert all(row['id'] != 'nowhere' for row in result['rows'])

    def test_empty_list_returns_the_week_axis_without_computing(self, monkeypatch):
        """No target means no night grid is built at all."""

        def _fail(*_a, **_k):
            raise AssertionError('no grid should be built for an empty list')

        monkeypatch.setattr(visibility_calendar, 'build_night_context', _fail)
        result = visibility_heatmap.build_heatmap([], _PARIS, _START, [date(2026, 12, 24)], weeks=3)
        assert result['rows'] == []
        assert [week['full_moon'] for week in result['weeks']] == [False, False, True]
        assert all(week['dark_hours'] is None for week in result['weeks'])

    def test_failed_night_leaves_a_gap_not_a_zero(self, monkeypatch):
        """A night whose grid fails is None for every row; the other weeks are computed."""
        real = visibility_calendar.build_night_context

        def _flaky(lat, lon, tz, night):
            if night == date(2026, 12, 20):
                raise RuntimeError('ephemeris unavailable')
            return real(lat, lon, tz, night)

        monkeypatch.setattr(visibility_calendar, 'build_night_context', _flaky)
        result = visibility_heatmap.build_heatmap([_row('dso-m31', 10.68, 41.27)], _PARIS, _START, [], weeks=3)
        hours = result['rows'][0]['hours']
        assert hours[1] is None and hours[0] is not None and hours[2] is not None
        assert result['weeks'][1]['dark_hours'] is None

    def test_results_and_night_grids_are_cached(self, monkeypatch):
        """A repeated request is served from cache; another list reuses the night grids."""
        calls = []
        real = visibility_calendar.build_night_context

        def _counting(*args):
            calls.append(args)
            return real(*args)

        monkeypatch.setattr(visibility_calendar, 'build_night_context', _counting)
        first = visibility_heatmap.build_heatmap([_row('dso-m31', 10.68, 41.27)], _PARIS, _START, [], weeks=2)
        again = visibility_heatmap.build_heatmap([_row('dso-m31', 10.68, 41.27)], _PARIS, _START, [], weeks=2)
        other = visibility_heatmap.build_heatmap([_row('dso-m33', 23.46, 30.66)], _PARIS, _START, [], weeks=2)
        assert again is first
        assert len(calls) == 2
        assert other['rows'][0]['id'] == 'dso-m33'


class TestResolveDatasetTargets:
    @pytest.fixture(autouse=True)
    def _dataset(self, monkeypatch):
        targets = [
            _target('dso-m31', 0.712, 41.27, name='M 31'),
            _target('body-jupiter', 5.0, 22.0, category='bodies', name='Jupiter'),
            _target('dso-lost', 0.0, 0.0, name='Lost', coordinates=False),
        ]
        dataset = {'loaded': True, 'targets': targets, 'metadata': {}}
        monkeypatch.setattr(visibility_heatmap.skytonight_targets, 'load_targets_dataset', lambda *a, **k: dataset)

    def test_ids_and_names_resolve_in_order_without_duplicates(self):
        """Target ids and names both resolve; the same target twice gives one row."""
        placed, unsupported = visibility_heatmap.resolve_dataset_targets(['dso-m31', 'M 31'])
        assert unsupported == []
        assert placed == [{'id': 'dso-m31', 'name': 'M 31', 'ra_deg': pytest.approx(10.68), 'dec_deg': 41.27}]

    def test_moving_unknown_and_unplaced_targets_are_reported(self):
        """Bodies are moving targets; unknown names and targets without coordinates are not found."""
        placed, unsupported = visibility_heatmap.resolve_dataset_targets(['body-jupiter', 'NGC 9999', 'dso-lost'])
        assert placed == []
        assert unsupported == [
            {'name': 'Jupiter', 'reason': 'moving_target'},
            {'name': 'NGC 9999', 'reason': 'not_found'},
            {'name': 'Lost', 'reason': 'not_found'},
        ]

    def test_no_network_fallback(self, monkeypatch):
        """An unknown name is never sent to SIMBAD."""
        monkeypatch.setattr(
            visibility_calendar.object_info,
            '_resolve_via_simbad',
            lambda *_a, **_k: (_ for _ in ()).throw(AssertionError('SIMBAD must not be called')),
        )
        _placed, unsupported = visibility_heatmap.resolve_dataset_targets(['Unknown Thing'])
        assert unsupported == [{'name': 'Unknown Thing', 'reason': 'not_found'}]
