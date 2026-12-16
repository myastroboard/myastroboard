"""Tests for turning feature records into export rows (backend/exports/sources.py)."""

import pytest

from exports import sources
from skytonight.skytonight_models import SkyTonightTarget


@pytest.mark.usefixtures('fake_dataset')
class TestTargetsFromRecords:
    """SkyTonight rows posted by the browser."""

    def test_dataset_gives_designation_common_name_and_position(self):
        (target,) = sources.targets_from_records([{'name': 'NGC 1976'}])
        assert target.designation == 'M 42'
        assert target.common_name == 'Great Orion Nebula'
        assert target.ra_deg == pytest.approx(5.588 * 15)
        assert target.dec_deg == pytest.approx(-5.3897)
        assert (target.magnitude, target.size_arcmin) == (4.0, 90.0)

    def test_openngc_zero_padding_is_removed(self):
        """OpenNGC writes "NGC 0224"; other tools know "NGC 224" (here M 31 wins anyway)."""
        (target,) = sources.targets_from_records([{'name': 'Andromeda Galaxy'}])
        assert target.designation == 'M 31'
        assert sources._unpad('NGC 0224') == 'NGC 224'
        assert sources._unpad('IC 0010') == 'IC 10'

    def test_unknown_object_keeps_its_own_coordinates(self):
        (target,) = sources.targets_from_records(
            [{'name': 'Sh2-155', 'ra': '22h 56m 48s', 'dec': '+62d 37m 00s', 'type': 'Emission Nebula'}]
        )
        assert target.designation == 'Sh2-155'
        assert target.common_name == ''
        assert target.ra_deg == pytest.approx(344.2)
        assert target.dec_deg == pytest.approx(62.6167, abs=1e-3)

    def test_planet_is_moving_without_position(self):
        (target,) = sources.targets_from_records([{'name': 'Jupiter', 'type': 'Planet'}])
        assert target.moving is True
        assert target.placed is False

    def test_rows_without_name_or_not_objects_are_skipped(self):
        assert sources.targets_from_records([{'name': ''}, 'NGC 7000', None]) == []

    def test_cap(self, monkeypatch):
        monkeypatch.setattr(sources, 'MAX_EXPORT_TARGETS', 2)
        assert len(sources.targets_from_records([{'name': 'NGC 7000'}] * 5)) == 2


@pytest.mark.usefixtures('fake_dataset')
class TestPlanAndWishlist:
    """Plan My Night entries and wishlist items."""

    def test_plan_keeps_order_and_planned_times(self):
        payload = {
            'plan': {
                'entries': [
                    {
                        'name': 'NGC 7000',
                        'catalogue': 'OpenNGC',
                        'target_name': 'North America Nebula',
                        'timeline_start': '2026-12-16T21:00:00+01:00',
                        'timeline_end': '2026-12-16T22:30:00+01:00',
                        'planned_minutes': 90,
                    },
                    {'name': 'M 42', 'catalogue': 'Messier', 'planned_minutes': 60},
                ]
            }
        }
        first, second = sources.targets_from_plan(payload)
        assert (first.designation, first.planned_start, first.planned_minutes) == (
            'NGC 7000',
            '2026-12-16T21:00:00+01:00',
            90.0,
        )
        assert second.designation == 'M 42'

    def test_empty_plan(self):
        assert sources.targets_from_plan({'plan': None}) == []

    def test_plan_entry_common_name_used_when_the_dataset_has_none(self):
        payload = {'plan': {'entries': [{'name': 'Sh2-155', 'target_name': 'Cave Nebula', 'ra': 344.2, 'dec': 62.6}]}}
        (target,) = sources.targets_from_plan(payload)
        assert target.common_name == 'Cave Nebula'

    def test_plan_and_wishlist_skip_malformed_or_nameless_rows(self):
        rows = ['NGC 7000', {'name': ''}, {'name': 'M 42'}]
        assert [target.designation for target in sources.targets_from_plan({'plan': {'entries': rows}})] == ['M 42']
        assert [target.designation for target in sources.targets_from_wishlist(rows)] == ['M 42']

    def test_wishlist_item_without_frozen_position_takes_the_datasets(self):
        (target,) = sources.targets_from_wishlist([{'name': 'NGC 7000', 'ra_deg': None}])
        assert target.ra_deg == pytest.approx(20.988 * 15)

    def test_designation_falls_back_to_the_preferred_name(self):
        """A target known only by its familiar name keeps that name as designation."""
        target = SkyTonightTarget(
            target_id='dso-custom-1',
            category='dso',
            object_type='Nebula',
            preferred_name='Lonely Nebula',
            catalogue_names={'CommonName': 'Lonely Nebula'},
        )
        assert sources.designation_of(target) == 'Lonely Nebula'

    def test_wishlist_frozen_position_wins(self):
        (target,) = sources.targets_from_wishlist([{'name': 'NGC 7000', 'ra_deg': 315.0, 'dec_deg': 44.0}])
        assert (target.ra_deg, target.dec_deg) == (315.0, 44.0)


def _session(entries, nights=None, snapshot=None):
    return {
        'id': 's1',
        'nights': nights if nights is not None else [{'id': 'n1', 'date': '2026-12-14', 'sqm': 19.8}],
        'equipment_snapshot': snapshot,
        'entries': entries,
    }


@pytest.mark.usefixtures('fake_dataset')
class TestAcquisition:
    """Observation Log entries as acquisition rows."""

    def test_breakdown_rows_with_astrobin_ids_and_sqm(self):
        entry = {
            'name': 'NGC 7000',
            'night_id': 'n1',
            'filter_breakdown': [
                {'filter': 'Ha', 'filter_id': 'f-ha', 'frame_count': 20, 'sub_exposure_seconds': 300},
                {'filter': 'OIII', 'filter_id': None, 'frame_count': 15, 'sub_exposure_seconds': 300},
            ],
        }
        session = _session([entry])
        acquisition = sources.acquisition_from_entries([(session, entry)], {'f-ha': '1234'})
        assert acquisition.target_name == 'NGC 7000'
        assert acquisition.common_name == 'North America Nebula'
        assert [(row.filter_name, row.astrobin_filter_id, row.number, row.mean_sqm) for row in acquisition.rows] == [
            ('Ha', '1234', 20, 19.8),
            ('OIII', None, 15, 19.8),
        ]

    def test_entry_without_breakdown_is_one_row(self):
        entry = {'name': 'M 42', 'frame_count': 60, 'sub_exposure_seconds': 120}
        acquisition = sources.acquisition_from_entries([(_session([entry]), entry)], {})
        (row,) = acquisition.rows
        assert (row.date, row.number, row.duration_seconds, row.filter_name) == ('2026-12-14', 60, 120.0, '')

    def test_entry_without_frames_gives_no_rows(self):
        entry = {'name': 'M 42', 'frame_count': 0, 'sub_exposure_seconds': None}
        assert sources.acquisition_from_entries([(_session([entry]), entry)], {}).rows == ()

    def test_nights_are_sorted_and_equipment_merged(self):
        late = {'name': 'M 42', 'frame_count': 10, 'sub_exposure_seconds': 60}
        early = {'name': 'M 42', 'frame_count': 5, 'sub_exposure_seconds': 60}
        scope = {'telescope': {'name': 'Scope'}, 'camera': {'name': 'Cam'}, 'mount': None}
        late_session = _session([late], nights=[{'id': 'a', 'date': '2026-12-15'}], snapshot=scope)
        early_session = _session([early], nights=[{'id': 'b', 'date': '2026-12-01'}], snapshot=scope)
        acquisition = sources.acquisition_from_entries([(late_session, late), (early_session, early)], {})
        assert acquisition.nights == ['2026-12-01', '2026-12-15']
        assert acquisition.equipment == ('Scope', 'Cam')
        assert acquisition.total_seconds == 900

    def test_entry_snapshot_overrides_the_session_one(self):
        entry = {
            'name': 'M 42',
            'frame_count': 1,
            'sub_exposure_seconds': 1,
            'equipment_snapshot': {'lens': {'name': 'Lens'}},
        }
        session = _session([entry], snapshot={'telescope': {'name': 'Scope'}})
        assert sources.acquisition_from_entries([(session, entry)], {}).equipment == ('Lens',)

    def test_no_pairs(self):
        assert sources.acquisition_from_entries([], {}) is None

    def test_a_snapshot_that_is_not_an_object_names_no_equipment(self):
        entry = {'name': 'M 42', 'frame_count': 1, 'sub_exposure_seconds': 1}
        session = _session([entry], snapshot='Scope')
        assert sources.acquisition_from_entries([(session, entry)], {}).equipment == ()


class TestPairs:
    """Finding the log entries an export reads."""

    def test_entry_pairs_finds_only_the_named_entry(self, monkeypatch):
        session = {'id': 's1', 'entries': ['junk', {'id': 'e1'}, {'id': 'e2'}]}
        monkeypatch.setattr(sources.observation_sessions, 'get_session', lambda *args: session)
        assert sources.entry_pairs('u', 's1', 'e2') == [(session, {'id': 'e2'})]
        assert sources.entry_pairs('u', 's1', 'missing') == []

    def test_entry_pairs_of_an_unknown_session(self, monkeypatch):
        monkeypatch.setattr(sources.observation_sessions, 'get_session', lambda *args: None)
        assert sources.entry_pairs('u', 's1', 'e1') == []

    def test_astrodex_item_pairs_gathers_entries_across_sessions(self, monkeypatch):
        first = {'id': 's1', 'entries': [{'id': 'e1', 'astrodex_item_id': 'a1'}, {'id': 'e2', 'astrodex_item_id': 'b'}]}
        second = {'id': 's2', 'entries': [{'id': 'e3', 'astrodex_item_id': 'a1'}]}
        monkeypatch.setattr(
            sources.observation_sessions, 'load_user_sessions', lambda *args: {'sessions': ['junk', first, second]}
        )
        pairs = sources.astrodex_item_pairs('u', 'a1')
        assert [(session['id'], entry['id']) for session, entry in pairs] == [('s1', 'e1'), ('s2', 'e3')]
