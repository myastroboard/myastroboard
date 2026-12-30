"""Tests for observation/fits_import.py: grouping FITS header records into nights,
targets and filters, the remembered mappings, and applying a reviewed import to the
Observation Log (merge with a night already logged, idempotent re-import)."""

import time
import uuid
from typing import Any

import pytest

from observation import fits_import, observation_sessions
from utils.auth import user_manager

PARIS = fits_import.timezone_for('Europe/Paris')

DATASET = {
    'm31': {
        'group_id': 'dso-openngc-ngc0224',
        'aliases': {'Messier': 'M 31', 'OpenNGC': 'NGC 0224', 'CommonName': 'Andromeda Galaxy'},
        'object_type': 'Galaxy',
        'constellation': 'And',
        'ra_deg': 10.6848,
        'dec_deg': 41.2690,
    },
    'ngc7000': {
        'group_id': 'dso-openngc-ngc7000',
        'aliases': {'OpenNGC': 'NGC 7000', 'Caldwell': 'C 20', 'CommonName': 'North America Nebula'},
        'object_type': 'HII Ionized region',
        'constellation': 'Cyg',
        'ra_deg': 314.8214,
        'dec_deg': 44.5288,
    },
}


@pytest.fixture(autouse=True)
def fake_dataset(monkeypatch):
    """A two-object SkyTonight dataset: no catalogue file needed."""

    def lookup(name: Any, catalogue: Any = '') -> dict[str, Any]:
        return dict(DATASET.get(fits_import.normalize_object(str(name)), {}))

    monkeypatch.setattr(fits_import.target_coordinates, 'lookup_dataset_entry', lookup)


@pytest.fixture
def user():
    username = f'fits_{uuid.uuid4().hex[:8]}'
    user_manager.create_user(username, 'test123', 'user')
    return user_manager.get_user_by_username(username)


def _frame(**fields: Any) -> dict[str, Any]:
    frame = {
        'object': 'M 31',
        'date_obs': '2026-10-04T21:00:00',
        'exposure': 300,
        'filter': 'Ha',
        'imagetyp': 'Light',
        'telescop': 'Refractor',
        'instrume': 'ZWO ASI2600MM Pro',
        'eqmode': '',
        'stack_count': None,
        'total_exposure': None,
    }
    frame.update(fields)
    return frame


class TestCleaning:
    def test_calibration_frames_are_recognised(self):
        """Darks, flats, bias and offsets are calibration; light frames are not."""
        for value in ('Dark', 'Flat Field', 'BIAS', 'Offset', 'Dark Flat'):
            assert fits_import.is_calibration(value)
        assert not fits_import.is_calibration('Light')
        assert not fits_import.is_calibration('')

    def test_panel_suffixes_are_split_from_the_object(self):
        """Mosaic panels name the same target; a plain designation keeps its digits."""
        assert fits_import.split_panel('M31 panel 2') == ('M31', '2')
        assert fits_import.split_panel('M 31 - Panneau 3') == ('M 31', '3')
        assert fits_import.split_panel('NGC 7000_P4') == ('NGC 7000', '4')
        assert fits_import.split_panel('mosaic_NGC 7000') == ('NGC 7000', None)
        assert fits_import.split_panel('NGC 7000') == ('NGC 7000', None)
        assert fits_import.split_panel('Sh2-155') == ('Sh2-155', None)
        assert fits_import.split_panel('- panel 2') == ('- panel 2', None)
        assert fits_import.split_panel('M31\t\tpanel\t2') == ('M31', '2')

    def test_split_panel_is_linear_on_long_separator_runs(self):
        """A long run of separators cannot make the panel pattern backtrack quadratically."""
        hostile = 'M31' + '\t' * 50_000 + 'x'
        started = time.perf_counter()
        assert fits_import.split_panel(hostile) == (hostile, None)
        assert time.perf_counter() - started < 1.0

    def test_date_obs_is_read_as_utc(self):
        """A DATE-OBS without zone is UTC, and a trailing Z is accepted."""
        frame = fits_import.coerce_frame(_frame(date_obs='2026-10-04T21:00:00Z'))
        assert frame is not None and frame['date_obs'].isoformat() == '2026-10-04T21:00:00+00:00'
        assert fits_import.coerce_frame(_frame(date_obs='not a date'))['date_obs'] is None

    def test_out_of_range_numbers_are_dropped(self):
        """A negative or absurd exposure is unknown rather than trusted."""
        assert fits_import.coerce_frame(_frame(exposure=-5))['exposure'] is None
        assert fits_import.coerce_frame(_frame(exposure='abc'))['exposure'] is None
        assert fits_import.coerce_frame('not a dict') is None

    def test_night_runs_from_noon_to_noon_in_local_time(self):
        """A frame at 02:00 local belongs to the evening before."""
        evening = fits_import.coerce_frame(_frame(date_obs='2026-10-04T20:00:00'))['date_obs']
        after_midnight = fits_import.coerce_frame(_frame(date_obs='2026-10-05T00:30:00'))['date_obs']
        assert fits_import.night_date(evening, PARIS) == '2026-10-04'
        assert fits_import.night_date(after_midnight, PARIS) == '2026-10-04'

    def test_unknown_time_zone_falls_back_to_utc(self):
        assert fits_import.timezone_for('Not/AZone').key == 'UTC'

    def test_site_offset_comes_from_date_loc(self):
        """DATE-LOC minus DATE-OBS, to the quarter hour; unreadable or absurd offsets are unknown."""
        utc = fits_import._parse_utc('2023-12-18T03:28:34.114')
        assert fits_import.site_offset('2023-12-17T21:28:34.114', utc).total_seconds() == -6 * 3600
        assert fits_import.site_offset('2023-12-18T09:13:40', utc).total_seconds() == 5.75 * 3600
        assert fits_import.site_offset('2023-12-19T09:00:00', utc) is None
        assert fits_import.site_offset('yesterday', utc) is None
        assert fits_import.site_offset('', utc) is None
        assert fits_import.site_offset('2023-12-17T21:28:34', None) is None

    def test_date_obs_with_an_offset_is_converted_to_utc(self):
        frame = fits_import.coerce_frame(_frame(date_obs='2026-10-04T23:00:00+02:00'))
        assert frame is not None and frame['date_obs'].isoformat() == '2026-10-04T21:00:00+00:00'


class TestGrouping:
    def test_unit_frames_are_grouped_per_filter_and_sub_exposure(self):
        """Each filter gets its frame count; two sub-exposures make two rows."""
        frames = [_frame(filter='Ha') for _ in range(3)] + [_frame(filter='OIII', exposure=180) for _ in range(2)]
        frames.append(_frame(filter='Ha', exposure=600))
        nights, skipped = fits_import.group_frames(frames, PARIS)
        assert skipped == {'calibration': 0, 'no_object': 0, 'no_date': 0, 'invalid': 0}
        group = nights[0]['groups'][0]
        assert [(row['filter'], row['frame_count'], row['sub_exposure_seconds']) for row in group['filters']] == [
            ('Ha', 3, 300.0),
            ('Ha', 1, 600.0),
            ('OIII', 2, 180.0),
        ]
        assert group['frame_count'] == 6
        assert group['integration_minutes'] == round((3 * 300 + 600 + 2 * 180) / 60, 2)

    def test_calibration_nameless_and_undated_files_are_left_out(self):
        frames = [_frame(), _frame(imagetyp='Dark'), _frame(object=''), _frame(date_obs=''), 'junk']
        nights, skipped = fits_import.group_frames(frames, PARIS)
        assert skipped == {'calibration': 1, 'no_object': 1, 'no_date': 1, 'invalid': 1}
        assert nights[0]['groups'][0]['frame_count'] == 1

    def test_nights_and_devices_split_groups(self):
        """Two nights, or the same target from two cameras, are separate groups."""
        frames = [
            _frame(date_obs='2026-10-04T21:00:00'),
            _frame(date_obs='2026-10-05T21:00:00'),
            _frame(date_obs='2026-10-05T21:10:00', telescop='S50_1234', eqmode='1'),
        ]
        nights, _skipped = fits_import.group_frames(frames, PARIS)
        assert [night['date'] for night in nights] == ['2026-10-04', '2026-10-05']
        assert len(nights[1]['groups']) == 2

    def test_mosaic_panels_make_one_group(self):
        """'M31 panel 1' and 'M31 panel 2' count for one target, with the panel count."""
        frames = [_frame(object='M31 panel 1'), _frame(object='M31 panel 2'), _frame(object='M31 panel 2')]
        nights, _skipped = fits_import.group_frames(frames, PARIS)
        groups = nights[0]['groups']
        assert len(groups) == 1
        assert groups[0]['panels'] == 2 and groups[0]['frame_count'] == 3

    def test_stacked_files_count_only_without_unit_frames(self):
        """Unit frames win; a stacked file alone gives its frames and total exposure."""
        stacked = _frame(stack_count=900, total_exposure=9000, exposure=10)
        nights, _skipped = fits_import.group_frames([stacked, _frame(exposure=10)], PARIS)
        assert nights[0]['groups'][0]['frame_count'] == 1
        nights, _skipped = fits_import.group_frames([stacked], PARIS)
        group = nights[0]['groups'][0]
        assert group['stacked'] and group['frame_count'] == 900 and group['integration_minutes'] == 150.0

    def test_the_largest_cumulative_stack_wins(self):
        """Seestar keeps saving cumulative stacks: the biggest holds the night, never their sum."""
        frames = [
            _frame(stack_count=60, total_exposure=600, exposure=10),
            _frame(stack_count=605, total_exposure=6050, exposure=10, date_obs='2026-10-04T23:00:00'),
        ]
        nights, _skipped = fits_import.group_frames(frames, PARIS)
        group = nights[0]['groups'][0]
        assert group['frame_count'] == 605
        assert group['integration_minutes'] == round(6050 / 60, 2)

    def test_unknown_exposure_leaves_integration_unknown(self):
        nights, _skipped = fits_import.group_frames([_frame(exposure=None)], PARIS)
        assert nights[0]['groups'][0]['integration_minutes'] is None

    def test_a_remote_site_keeps_its_own_nights_and_hours(self):
        """N.I.N.A. files from a site at UTC-7, read from Paris: nights and times are the site's.

        05:30 at the site is 13:30 in Paris, past noon: without DATE-LOC that frame would move
        to the next night.
        """
        frames = [
            _frame(date_obs='2026-10-05T02:00:00', date_loc='2026-10-04T19:00:00'),
            _frame(date_obs='2026-10-05T12:30:00', date_loc='2026-10-05T05:30:00'),
        ]
        nights, _skipped = fits_import.group_frames(frames, PARIS)
        assert [night['date'] for night in nights] == ['2026-10-04']
        assert nights[0]['groups'][0]['frame_count'] == 2
        preview = fits_import.build_preview('nobody', frames, {}, 'Europe/Paris', [])
        night = preview['nights'][0]
        assert (night['start_time'], night['end_time']) == ('19:00', '05:30')
        without_site_time = [{**frame, 'date_loc': ''} for frame in frames]
        nights, _skipped = fits_import.group_frames(without_site_time, PARIS)
        assert [night['date'] for night in nights] == ['2026-10-04', '2026-10-05']

    def test_a_smaller_stack_saved_later_does_not_replace_the_largest(self):
        frames = [
            _frame(stack_count=605, total_exposure=6050, exposure=10),
            _frame(stack_count=60, total_exposure=600, exposure=10, date_obs='2026-10-04T23:00:00'),
        ]
        nights, _skipped = fits_import.group_frames(frames, PARIS)
        assert nights[0]['groups'][0]['frame_count'] == 605

    def test_stack_without_sub_exposure_derives_it_from_the_total(self):
        nights, _skipped = fits_import.group_frames(
            [_frame(stack_count=100, total_exposure=1000, exposure=None)], PARIS
        )
        group = nights[0]['groups'][0]
        assert group['filters'][0]['sub_exposure_seconds'] == 10.0
        assert group['integration_minutes'] == round(1000 / 60, 2)

    def test_stack_without_total_uses_frames_times_sub_exposure(self):
        nights, _skipped = fits_import.group_frames([_frame(stack_count=30, total_exposure=None, exposure=20)], PARIS)
        assert nights[0]['groups'][0]['integration_minutes'] == 10.0

    def test_stack_without_any_exposure_leaves_integration_unknown(self):
        nights, _skipped = fits_import.group_frames([_frame(stack_count=30, total_exposure=None, exposure=None)], PARIS)
        assert nights[0]['groups'][0]['integration_minutes'] is None


class TestTargets:
    def test_resolved_target_keeps_the_designation_the_file_used(self):
        """'C 20' stays C 20 (Caldwell), with every alias for duplicate detection."""
        target = fits_import.resolve_target('NGC 7000')
        assert target is not None
        assert (target['name'], target['catalogue']) == ('NGC 7000', 'OpenNGC')
        assert target['common_name'] == 'North America Nebula'
        assert target['constellation'] == 'Cygnus'
        assert target['ra'] == round(314.8214 / 15, 5)

    def test_unknown_target_is_none(self):
        assert fits_import.resolve_target('My comet') is None

    def test_a_name_not_among_the_aliases_takes_the_preferred_designation(self):
        aliases = {'CommonName': 'Andromeda Galaxy', 'OpenNGC': 'NGC 0224', 'Messier': 'M 31'}
        assert fits_import._alias_catalogue(aliases, 'Andromeda') == ('Messier', 'M 31')

    def test_without_aliases_the_name_is_kept_as_written(self):
        assert fits_import._alias_catalogue({'CommonName': 'Andromeda Galaxy'}, 'Andromeda') == ('', 'Andromeda')

    def test_a_remembered_target_that_no_longer_resolves_falls_back_to_the_object(self):
        """The mapping points to a name the dataset lost: the OBJECT is resolved instead."""
        mappings = fits_import._empty_mappings()
        fits_import.remember_object(mappings, 'M 31', 'Gone object')
        target, remembered = fits_import._target_for('M 31', mappings)
        assert target is not None and target['name'] == 'M 31' and remembered is False


class TestMappings:
    def test_equipment_is_remembered_per_device_and_mount_mode(self, user):
        """The same Seestar alt-az and equatorial maps to two combinations."""
        mappings = fits_import.load_mappings(user.user_id)
        fits_import.remember_equipment(mappings, 'S50_1234', '0', 'Seestar S50', 'combo-altaz')
        fits_import.remember_equipment(mappings, 'S50_1234', '1', 'Seestar S50', 'combo-eq')
        assert fits_import.save_mappings(user.user_id, mappings)
        stored = fits_import.load_mappings(user.user_id)
        assert fits_import.find_equipment_mapping(stored, 's50_1234', '0')['combination_id'] == 'combo-altaz'
        assert fits_import.find_equipment_mapping(stored, 'S50_1234', '1')['combination_id'] == 'combo-eq'

    def test_remembering_again_updates_the_mapping(self, user):
        mappings = fits_import.load_mappings(user.user_id)
        fits_import.remember_equipment(mappings, 'Cam', '', '', 'a')
        fits_import.remember_equipment(mappings, 'Cam', '', '', 'b')
        assert len(mappings['equipment']) == 1 and mappings['equipment'][0]['combination_id'] == 'b'

    def test_object_names_are_remembered_and_forgotten(self, user):
        """A free OBJECT resolves through its mapping until it is deleted."""
        mappings = fits_import.load_mappings(user.user_id)
        fits_import.remember_object(mappings, 'Andromeda wide', 'M 31')
        fits_import.save_mappings(user.user_id, mappings)
        nights, _skipped = fits_import.group_frames([_frame(object='Andromeda wide')], PARIS)
        preview = fits_import.build_preview(user.user_id, [_frame(object='Andromeda wide')], {}, 'Europe/Paris', [])
        group = preview['nights'][0]['groups'][0]
        assert nights and group['target']['name'] == 'M 31' and group['target_remembered']
        mapping_id = fits_import.load_mappings(user.user_id)['objects'][0]['id']
        assert fits_import.delete_mapping(user.user_id, 'objects', mapping_id)
        assert not fits_import.delete_mapping(user.user_id, 'objects', mapping_id)
        assert not fits_import.delete_mapping(user.user_id, 'nonsense', mapping_id)

    def test_stored_mappings_of_the_wrong_shape_are_ignored(self, monkeypatch):
        monkeypatch.setattr(
            fits_import.documents, 'get_document', lambda *args: {'equipment': 'junk', 'objects': [{'key': 'm31'}, 3]}
        )
        mappings = fits_import.load_mappings('someone')
        assert mappings == {'equipment': [], 'objects': [{'key': 'm31'}], 'filters': []}

    def test_a_failed_save_is_reported(self, monkeypatch):
        def fail(*args: Any) -> None:
            raise OSError('disk full')

        monkeypatch.setattr(fits_import.documents, 'put_document', fail)
        assert fits_import.save_mappings('someone', fits_import._empty_mappings()) is False

    def test_object_names_are_looked_up_among_several(self):
        mappings = fits_import._empty_mappings()
        fits_import.remember_object(mappings, 'Andromeda wide', 'M 31')
        fits_import.remember_object(mappings, 'Veil east', 'NGC 6992')
        assert fits_import.find_object_mapping(mappings, 'veil EAST')['target'] == 'NGC 6992'

    def test_remembering_an_object_again_updates_its_target(self):
        mappings = fits_import._empty_mappings()
        fits_import.remember_object(mappings, 'Andromeda wide', 'M 31')
        fits_import.remember_object(mappings, 'Andromeda_Wide', 'NGC 224')
        assert len(mappings['objects']) == 1
        assert mappings['objects'][0]['target'] == 'NGC 224' and mappings['objects'][0]['object'] == 'Andromeda_Wide'

    def test_remembering_an_object_needs_a_name_and_a_target(self):
        mappings = fits_import._empty_mappings()
        fits_import.remember_object(mappings, '', 'M 31')
        fits_import.remember_object(mappings, 'Andromeda', '')
        assert mappings['objects'] == []

    def test_object_name_count_is_capped(self, monkeypatch):
        monkeypatch.setattr(fits_import, 'MAX_MAPPINGS', 2)
        mappings = fits_import._empty_mappings()
        for index in range(3):
            fits_import.remember_object(mappings, f'Field {index}', 'M 31')
        assert [row['object'] for row in mappings['objects']] == ['Field 1', 'Field 2']

    def test_mapping_count_is_capped(self, user, monkeypatch):
        monkeypatch.setattr(fits_import, 'MAX_MAPPINGS', 2)
        mappings = fits_import.load_mappings(user.user_id)
        for index in range(4):
            fits_import.remember_equipment(mappings, f'Cam{index}', '', '', 'combo')
        assert len(mappings['equipment']) == 2


class TestFilterLinks:
    FILTERS = [{'id': 'f-lp', 'name': 'LP'}, {'id': 'f-uvir', 'name': 'UV/IR Cut'}]

    def test_a_filter_named_like_the_header_value_is_suggested(self):
        """Case, spaces and dashes are ignored; an unknown value suggests nothing."""
        mappings = fits_import._empty_mappings()
        assert fits_import.suggest_filter(mappings, 'S50_1', 'lp', self.FILTERS) == ('f-lp', False)
        assert fits_import.suggest_filter(mappings, 'S50_1', 'IRCUT', self.FILTERS) == (None, False)
        assert fits_import.suggest_filter(mappings, 'S50_1', '', self.FILTERS) == (None, False)

    def test_the_only_filter_of_the_named_family_is_suggested(self):
        """'Ha' finds the one H-Alpha filter, by its type or by a word of its name."""
        mappings = fits_import._empty_mappings()
        by_type = [{'id': 'f-ha', 'name': 'Antlia 3nm', 'filter_type': 'H-Alpha'}, *self.FILTERS]
        by_name = [{'id': 'f-ha', 'name': 'Baader H-Alpha 7nm', 'filter_type': 'Narrowband'}, *self.FILTERS]
        assert fits_import.suggest_filter(mappings, 'Cam', 'Ha', by_type) == ('f-ha', False)
        assert fits_import.suggest_filter(mappings, 'Cam', 'H-alpha', by_name) == ('f-ha', False)
        rgb = [{'id': 'f-r', 'name': 'Red'}, {'id': 'f-g', 'name': 'Baader G'}]
        assert fits_import.suggest_filter(mappings, 'Cam', 'Green', rgb) == ('f-g', False)

    def test_a_name_word_counts_only_with_a_fitting_type(self):
        """The 'L' of a dual-band 'L-eXtreme' is not luminance; the Lum filter is the one."""
        mappings = fits_import._empty_mappings()
        filters = [
            {'id': 'f-dual', 'name': 'Optolong L-eXtreme', 'filter_type': 'Dual-band'},
            {'id': 'f-lum', 'name': 'Astronomik L-2', 'filter_type': 'LRGB'},
        ]
        assert fits_import.suggest_filter(mappings, 'Cam', 'L', filters) == ('f-lum', False)

    def test_two_filters_of_the_family_or_an_unknown_value_suggest_nothing(self):
        mappings = fits_import._empty_mappings()
        two = [
            {'id': 'f1', 'name': 'Baader OIII 8.5nm', 'filter_type': 'OIII'},
            {'id': 'f2', 'name': 'Antlia OIII 3nm', 'filter_type': 'OIII'},
        ]
        assert fits_import.suggest_filter(mappings, 'Cam', 'OIII', two) == (None, False)
        assert fits_import.suggest_filter(mappings, 'Cam', 'Duo', two) == (None, False)

    def test_a_remembered_link_wins_per_camera(self):
        """The IRCUT of one Seestar is linked; another camera's IRCUT is not."""
        mappings = fits_import._empty_mappings()
        fits_import.remember_filter(mappings, 'S50_1', 'IRCUT', 'f-uvir')
        assert fits_import.suggest_filter(mappings, 'S50_1', 'ircut', self.FILTERS) == ('f-uvir', True)
        assert fits_import.suggest_filter(mappings, 'Other', 'IRCUT', self.FILTERS) == (None, False)
        fits_import.remember_filter(mappings, 'S50_1', 'IRCUT', 'f-lp')
        assert len(mappings['filters']) == 1 and mappings['filters'][0]['filter_id'] == 'f-lp'

    def test_a_remembered_filter_no_longer_usable_is_not_suggested(self):
        mappings = fits_import._empty_mappings()
        fits_import.remember_filter(mappings, 'S50_1', 'IRCUT', 'f-gone')
        assert fits_import.suggest_filter(mappings, 'S50_1', 'IRCUT', self.FILTERS) == (None, False)

    def test_preview_rows_carry_the_suggestion(self, user):
        preview = fits_import.build_preview(user.user_id, [_frame(filter='LP')], {}, 'UTC', [], self.FILTERS)
        row = preview['nights'][0]['groups'][0]['filters'][0]
        assert row['filter_id'] == 'f-lp' and row['filter_remembered'] is False

    def test_merge_matches_rows_on_their_equipment_filter(self):
        """A row typed by hand as 'UV/IR Cut' and the imported 'IRCUT' row are one filter."""
        existing = [
            {'id': 'r1', 'filter': 'UV/IR Cut', 'filter_id': 'f-uvir', 'frame_count': 5, 'sub_exposure_seconds': 10}
        ]
        imported = [{'filter': 'UV/IR Cut', 'filter_id': 'f-uvir', 'frame_count': 8, 'sub_exposure_seconds': 10}]
        merged = fits_import.merge_filter_rows(existing, imported)
        assert len(merged) == 1 and merged[0]['frame_count'] == 8 and merged[0]['id'] == 'r1'

    def test_merge_without_links_matches_rows_on_their_name(self):
        existing = [{'id': 'r1', 'filter': 'LP', 'frame_count': 5, 'sub_exposure_seconds': 10}]
        imported = [{'filter': 'LP', 'filter_id': None, 'frame_count': 3, 'sub_exposure_seconds': 10}]
        assert fits_import.merge_filter_rows(existing, imported)[0]['frame_count'] == 5

    def test_merge_links_an_existing_row_that_had_no_filter(self):
        """A hand-typed 'LP' row and an imported 'LP' linked to the LP filter are one row, now linked."""
        existing = [{'id': 'r1', 'filter': 'LP', 'frame_count': 5, 'sub_exposure_seconds': 10}, 'junk']
        imported = [{'filter': 'LP', 'filter_id': 'f-lp', 'frame_count': 3, 'sub_exposure_seconds': 10}]
        merged = fits_import.merge_filter_rows(existing, imported)
        assert len(merged) == 1
        assert merged[0]['id'] == 'r1' and merged[0]['filter_id'] == 'f-lp' and merged[0]['frame_count'] == 5

    def test_merge_keeps_a_row_linked_to_another_filter_apart(self):
        """Same name, but already linked to another equipment filter: a separate row."""
        existing = [{'id': 'r1', 'filter': 'LP', 'filter_id': 'f-other', 'frame_count': 5, 'sub_exposure_seconds': 10}]
        imported = [{'filter': 'LP', 'filter_id': 'f-lp', 'frame_count': 3, 'sub_exposure_seconds': 10}]
        assert len(fits_import.merge_filter_rows(existing, imported)) == 2

    def test_remembering_a_filter_needs_a_value_and_a_filter(self):
        mappings = fits_import._empty_mappings()
        fits_import.remember_filter(mappings, 'S50_1', '', 'f-lp')
        fits_import.remember_filter(mappings, 'S50_1', 'LP', '')
        assert mappings['filters'] == []

    def test_filter_link_count_is_capped(self, monkeypatch):
        """Past the cap, the oldest link is dropped for the new one."""
        monkeypatch.setattr(fits_import, 'MAX_MAPPINGS', 2)
        mappings = fits_import._empty_mappings()
        for index in range(3):
            fits_import.remember_filter(mappings, 'S50_1', f'F{index}', 'f-lp')
        assert [row['filter'] for row in mappings['filters']] == ['F1', 'F2']


class TestPreview:
    def test_suggests_the_remembered_combination_if_still_accessible(self, user):
        mappings = fits_import.load_mappings(user.user_id)
        fits_import.remember_equipment(mappings, 'Refractor', '', '', 'combo-1')
        fits_import.save_mappings(user.user_id, mappings)
        preview = fits_import.build_preview(user.user_id, [_frame()], {}, 'Europe/Paris', [{'id': 'combo-1'}])
        assert preview['nights'][0]['groups'][0]['combination_id'] == 'combo-1'
        preview = fits_import.build_preview(user.user_id, [_frame()], {}, 'Europe/Paris', [])
        assert preview['nights'][0]['groups'][0]['combination_id'] is None

    def test_a_night_already_logged_at_this_place_is_offered_for_merge(self, user):
        session = observation_sessions.create_session(
            user.user_id, user.username, {'date': '2026-10-04', 'location_id': 'loc-1'}
        )
        observation_sessions.add_entry(
            user.user_id, session['id'], {'name': 'M 31', 'catalogue': 'Messier', 'frame_count': 4}
        )
        preview = fits_import.build_preview(user.user_id, [_frame()], {'location_id': 'loc-1'}, 'Europe/Paris', [])
        night = preview['nights'][0]
        assert night['existing_session_id'] == session['id']
        assert night['groups'][0]['existing_entry']['frame_count'] == 4
        other_place = fits_import.build_preview(user.user_id, [_frame()], {'location_id': 'loc-2'}, 'Europe/Paris', [])
        assert other_place['nights'][0]['existing_session_id'] is None

    def test_a_session_at_this_place_on_other_nights_is_not_offered(self):
        sessions = [{'id': 's1', 'location_id': 'loc-1', 'nights': ['junk', {'id': 'n1', 'date': '2026-10-03'}]}]
        assert fits_import.existing_nights(sessions, {'location_id': 'loc-1'}).get('2026-10-04') is None

    def test_another_target_on_the_logged_night_is_a_new_entry(self, user):
        """The night is offered for merge, but NGC 7000 has no entry there yet."""
        session = observation_sessions.create_session(
            user.user_id, user.username, {'date': '2026-10-04', 'location_id': 'loc-1'}
        )
        observation_sessions.add_entry(user.user_id, session['id'], {'name': 'M 31', 'catalogue': 'Messier'})
        frame = _frame(object='NGC 7000')
        preview = fits_import.build_preview(user.user_id, [frame], {'location_id': 'loc-1'}, 'Europe/Paris', [])
        night = preview['nights'][0]
        assert night['existing_session_id'] == session['id']
        assert night['groups'][0]['existing_entry'] is None


def _reviewed(preview: dict[str, Any], **group_fields: Any) -> list[dict[str, Any]]:
    nights = []
    for night in preview['nights']:
        groups = []
        for group in night['groups']:
            reviewed = dict(group)
            reviewed.update(group_fields)
            groups.append(reviewed)
        nights.append({**night, 'groups': groups})
    return nights


class TestApply:
    def test_creates_one_session_with_a_night_per_date(self, user):
        frames = [_frame(), _frame(date_obs='2026-10-05T21:00:00', object='NGC 7000', filter='OIII')]
        preview = fits_import.build_preview(user.user_id, frames, {}, 'Europe/Paris', [])
        result = fits_import.apply_import(user.user_id, user.username, _reviewed(preview), {'location_name': 'Field'})
        assert result['created_entries'] == 2 and result['updated_entries'] == 0
        session = observation_sessions.get_session(user.user_id, result['session_ids'][0])
        assert session is not None
        assert sorted(night['date'] for night in session['nights']) == ['2026-10-04', '2026-10-05']
        assert session['location_name'] == 'Field'
        entry = next(item for item in session['entries'] if item['name'] == 'M 31')
        assert entry['filter_breakdown'][0]['filter'] == 'Ha'
        assert entry['frame_count'] == 1 and entry['integration_minutes'] == 5.0
        assert entry['catalogue_group_id'] == 'dso-openngc-ngc0224'

    def test_importing_twice_changes_nothing(self, user):
        """Same files, same place: the entry is completed, never duplicated."""
        frames = [_frame() for _ in range(3)]
        location = {'location_id': None, 'location_name': 'Field'}
        preview = fits_import.build_preview(user.user_id, frames, location, 'Europe/Paris', [])
        first = fits_import.apply_import(user.user_id, user.username, _reviewed(preview), location)
        preview = fits_import.build_preview(user.user_id, frames, location, 'Europe/Paris', [])
        assert preview['nights'][0]['existing_session_id'] == first['session_ids'][0]
        second = fits_import.apply_import(user.user_id, user.username, _reviewed(preview), location)
        assert second['created_entries'] == 0 and second['updated_entries'] == 1
        session = observation_sessions.get_session(user.user_id, first['session_ids'][0])
        assert len(session['entries']) == 1 and session['entries'][0]['frame_count'] == 3

    def test_merge_adds_new_filters_and_keeps_the_larger_count(self, user):
        location = {'location_id': 'loc-1'}
        session = observation_sessions.create_session(
            user.user_id, user.username, {'date': '2026-10-04', 'location_id': 'loc-1'}
        )
        observation_sessions.add_entry(
            user.user_id,
            session['id'],
            {
                'name': 'M 31',
                'catalogue': 'Messier',
                'filter_breakdown': [{'filter': 'Ha', 'frame_count': 10, 'sub_exposure_seconds': 300}],
            },
        )
        frames = [_frame() for _ in range(4)] + [_frame(filter='OIII') for _ in range(2)]
        preview = fits_import.build_preview(user.user_id, frames, location, 'Europe/Paris', [])
        fits_import.apply_import(user.user_id, user.username, _reviewed(preview), location)
        entry = observation_sessions.get_session(user.user_id, session['id'])['entries'][0]
        rows = {row['filter']: row['frame_count'] for row in entry['filter_breakdown']}
        assert rows == {'Ha': 10, 'OIII': 2}
        assert entry['frame_count'] == 12

    def test_totals_typed_by_hand_are_not_lowered(self, user):
        location = {'location_id': 'loc-1'}
        session = observation_sessions.create_session(
            user.user_id, user.username, {'date': '2026-10-04', 'location_id': 'loc-1'}
        )
        observation_sessions.add_entry(
            user.user_id, session['id'], {'name': 'M 31', 'catalogue': 'Messier', 'frame_count': 50}
        )
        preview = fits_import.build_preview(user.user_id, [_frame()], location, 'Europe/Paris', [])
        fits_import.apply_import(user.user_id, user.username, _reviewed(preview), location)
        assert observation_sessions.get_session(user.user_id, session['id'])['entries'][0]['frame_count'] == 50

    def test_merge_without_named_filter_raises_plain_totals(self, user):
        """An entry logged with plain totals takes the larger count from unnamed files."""
        location = {'location_id': 'loc-1'}
        session = observation_sessions.create_session(
            user.user_id, user.username, {'date': '2026-10-04', 'location_id': 'loc-1'}
        )
        observation_sessions.add_entry(
            user.user_id, session['id'], {'name': 'M 31', 'catalogue': 'Messier', 'frame_count': 2}
        )
        frames = [_frame(filter='', exposure=60) for _ in range(3)]
        preview = fits_import.build_preview(user.user_id, frames, location, 'Europe/Paris', [])
        result = fits_import.apply_import(user.user_id, user.username, _reviewed(preview), location)
        assert result['updated_entries'] == 1
        entry = observation_sessions.get_session(user.user_id, session['id'])['entries'][0]
        assert entry['frame_count'] == 3 and entry['integration_minutes'] == 3.0
        assert entry['sub_exposure_seconds'] == 60.0 and not entry.get('filter_breakdown')

    def test_reimporting_unnamed_files_changes_nothing(self, user):
        location = {'location_name': 'Field'}
        frames = [_frame(filter='') for _ in range(2)]
        preview = fits_import.build_preview(user.user_id, frames, location, 'UTC', [])
        first = fits_import.apply_import(user.user_id, user.username, _reviewed(preview), location)
        preview = fits_import.build_preview(user.user_id, frames, location, 'UTC', [])
        second = fits_import.apply_import(user.user_id, user.username, _reviewed(preview), location)
        assert second['updated_entries'] == 1
        entry = observation_sessions.get_session(user.user_id, first['session_ids'][0])['entries'][0]
        assert entry['frame_count'] == 2

    def test_a_night_without_date_is_skipped(self, user):
        preview = fits_import.build_preview(user.user_id, [_frame()], {}, 'UTC', [])
        nights = _reviewed(preview)
        nights[0]['date'] = ''
        with pytest.raises(fits_import.ImportError_) as error:
            fits_import.apply_import(user.user_id, user.username, nights, {})
        assert error.value.code == 'nothing_to_import'

    def test_group_without_named_filter_keeps_plain_totals(self, user):
        preview = fits_import.build_preview(user.user_id, [_frame(filter=''), _frame(filter='')], {}, 'UTC', [])
        result = fits_import.apply_import(user.user_id, user.username, _reviewed(preview), {})
        entry = observation_sessions.get_session(user.user_id, result['session_ids'][0])['entries'][0]
        assert entry['filter_breakdown'] == []
        assert entry['frame_count'] == 2 and entry['sub_exposure_seconds'] == 300.0

    def test_mosaic_entry_notes_its_panels(self, user):
        frames = [_frame(object='M31 panel 1'), _frame(object='M31 panel 2')]
        preview = fits_import.build_preview(user.user_id, frames, {}, 'UTC', [])
        result = fits_import.apply_import(user.user_id, user.username, _reviewed(preview), {})
        entry = observation_sessions.get_session(user.user_id, result['session_ids'][0])['entries'][0]
        assert entry['notes'] == 'Mosaic: 2 panels'

    def test_entry_on_another_combination_keeps_its_own(self, user):
        preview = fits_import.build_preview(user.user_id, [_frame()], {}, 'UTC', [])
        nights = _reviewed(preview, combination_id='combo-b', combination_name='Scope B')
        result = fits_import.apply_import(user.user_id, user.username, nights, {'combination_id': 'combo-a'})
        entry = observation_sessions.get_session(user.user_id, result['session_ids'][0])['entries'][0]
        assert entry['combination_id'] == 'combo-b' and entry['combination_name'] == 'Scope B'

    def test_project_linker_is_applied_to_new_entries(self, user):
        preview = fits_import.build_preview(user.user_id, [_frame()], {}, 'UTC', [])
        result = fits_import.apply_import(
            user.user_id, user.username, _reviewed(preview), {}, link_project=lambda entry: 'project-1'
        )
        entry = observation_sessions.get_session(user.user_id, result['session_ids'][0])['entries'][0]
        assert entry['project_id'] == 'project-1'

    def test_excluded_or_targetless_groups_are_skipped(self, user):
        preview = fits_import.build_preview(user.user_id, [_frame()], {}, 'UTC', [])
        with pytest.raises(fits_import.ImportError_) as error:
            fits_import.apply_import(user.user_id, user.username, _reviewed(preview, include=False), {})
        assert error.value.code == 'nothing_to_import'
        with pytest.raises(fits_import.ImportError_):
            fits_import.apply_import(user.user_id, user.username, _reviewed(preview, target=None), {})

    def test_save_failure_is_reported(self, user, monkeypatch):
        preview = fits_import.build_preview(user.user_id, [_frame()], {}, 'UTC', [])
        monkeypatch.setattr(fits_import.observation_sessions, 'save_user_sessions', lambda *args, **kwargs: False)
        with pytest.raises(fits_import.ImportError_) as error:
            fits_import.apply_import(user.user_id, user.username, _reviewed(preview), {})
        assert error.value.code == 'save_failed'


class TestSingleFrameStackCount:
    """NCOMBINE = 1 / STACKCNT = 1 marks a single sub, not a stack."""

    def test_a_stack_count_of_one_is_a_unit_frame(self):
        assert fits_import.coerce_frame(_frame(stack_count=1))['stack_count'] is None
        assert fits_import.coerce_frame(_frame(stack_count=0))['stack_count'] is None
        assert fits_import.coerce_frame(_frame(stack_count=12))['stack_count'] == 12

    def test_a_night_of_subs_each_saying_one_counts_every_sub(self):
        nights, _skipped = fits_import.group_frames([_frame(stack_count=1) for _ in range(120)], PARIS)
        group = nights[0]['groups'][0]
        assert group['frame_count'] == 120 and group['integration_minutes'] == 600.0
        assert group['stacked'] is False


class TestMergeAfterLinking:
    """A filter linked between two imports of the same files is completed, not doubled."""

    def test_a_linked_row_completes_the_unlinked_row_of_its_header_value(self):
        existing = [{'id': 'r1', 'filter': 'Ha', 'frame_count': 40, 'sub_exposure_seconds': 300}]
        imported = [
            {
                'filter': 'Baader H-alpha 7nm',
                'header_filter': 'Ha',
                'filter_id': 'f-ha',
                'frame_count': 40,
                'sub_exposure_seconds': 300,
            }
        ]
        merged = fits_import.merge_filter_rows(existing, imported)
        assert len(merged) == 1
        assert merged[0]['id'] == 'r1' and merged[0]['frame_count'] == 40 and merged[0]['filter_id'] == 'f-ha'

    def test_frames_without_filter_match_the_no_filter_row(self):
        existing = [{'id': 'r1', 'filter': fits_import.NO_FILTER_LABEL, 'frame_count': 30, 'sub_exposure_seconds': 60}]
        imported = [{'filter': '', 'frame_count': 30, 'sub_exposure_seconds': 60}]
        merged = fits_import.merge_filter_rows(existing, imported)
        assert len(merged) == 1 and merged[0]['frame_count'] == 30

    def test_a_new_row_without_filter_is_named_no_filter(self):
        merged = fits_import.merge_filter_rows([], [{'filter': '', 'frame_count': 30, 'sub_exposure_seconds': 60}])
        assert merged[0]['filter'] == fits_import.NO_FILTER_LABEL

    def test_reimport_after_linking_a_filter_changes_nothing(self, user):
        location = {'location_id': 'loc-1'}
        frames = [_frame() for _ in range(4)]
        preview = fits_import.build_preview(user.user_id, frames, location, 'Europe/Paris', [])
        first = fits_import.apply_import(user.user_id, user.username, _reviewed(preview), location)
        preview = fits_import.build_preview(user.user_id, frames, location, 'Europe/Paris', [])
        nights = _reviewed(preview)
        # What the blueprint sends once 'Ha' is linked to an equipment filter
        nights[0]['groups'][0]['filters'] = [
            {**row, 'filter': 'Baader H-alpha 7nm', 'header_filter': row['filter'], 'filter_id': 'f-ha'}
            for row in nights[0]['groups'][0]['filters']
        ]
        fits_import.apply_import(user.user_id, user.username, nights, location)
        entry = observation_sessions.get_session(user.user_id, first['session_ids'][0])['entries'][0]
        assert entry['frame_count'] == 4 and len(entry['filter_breakdown']) == 1
        assert entry['filter_breakdown'][0]['filter_id'] == 'f-ha'

    def test_unfiltered_frames_join_an_existing_breakdown(self, user):
        location = {'location_id': 'loc-1'}
        session = observation_sessions.create_session(
            user.user_id, user.username, {'date': '2026-10-04', 'location_id': 'loc-1'}
        )
        observation_sessions.add_entry(
            user.user_id,
            session['id'],
            {
                'name': 'M 31',
                'catalogue': 'Messier',
                'filter_breakdown': [{'filter': 'Ha', 'frame_count': 20, 'sub_exposure_seconds': 300}],
            },
        )
        frames = [_frame() for _ in range(2)] + [_frame(filter='', exposure=60) for _ in range(30)]
        preview = fits_import.build_preview(user.user_id, frames, location, 'Europe/Paris', [])
        fits_import.apply_import(user.user_id, user.username, _reviewed(preview), location)
        entry = observation_sessions.get_session(user.user_id, session['id'])['entries'][0]
        rows = {row['filter']: row['frame_count'] for row in entry['filter_breakdown']}
        assert rows == {'Ha': 20, fits_import.NO_FILTER_LABEL: 30}
        assert entry['frame_count'] == 50


class TestUnknownSubExposure:
    """Frames whose sub-exposure is unknown are never silently dropped."""

    def test_a_new_entry_keeps_every_frame_as_plain_totals(self, user):
        frames = [_frame() for _ in range(100)] + [_frame(filter='L', exposure=None) for _ in range(50)]
        preview = fits_import.build_preview(user.user_id, frames, {}, 'UTC', [])
        result = fits_import.apply_import(user.user_id, user.username, _reviewed(preview), {})
        entry = observation_sessions.get_session(user.user_id, result['session_ids'][0])['entries'][0]
        assert entry['frame_count'] == 150
        assert entry['filter_breakdown'] == []
        assert entry['integration_minutes'] is None and entry['sub_exposure_seconds'] is None
        assert result['frames_without_exposure'] == 0

    def test_an_existing_breakdown_reports_the_frames_it_cannot_take(self, user):
        location = {'location_id': 'loc-1'}
        session = observation_sessions.create_session(
            user.user_id, user.username, {'date': '2026-10-04', 'location_id': 'loc-1'}
        )
        observation_sessions.add_entry(
            user.user_id,
            session['id'],
            {
                'name': 'M 31',
                'catalogue': 'Messier',
                'filter_breakdown': [{'filter': 'Ha', 'frame_count': 10, 'sub_exposure_seconds': 300}],
            },
        )
        frames = [_frame() for _ in range(12)] + [_frame(filter='L', exposure=None) for _ in range(5)]
        preview = fits_import.build_preview(user.user_id, frames, location, 'Europe/Paris', [])
        result = fits_import.apply_import(user.user_id, user.username, _reviewed(preview), location)
        assert result['frames_without_exposure'] == 5
        entry = observation_sessions.get_session(user.user_id, session['id'])['entries'][0]
        assert entry['frame_count'] == 12


class TestReviewedNumbers:
    """The counts sent back after review are checked like a header record's."""

    def test_numbers_that_are_not_numbers_become_unknown(self):
        group = fits_import.clean_group_numbers(
            {
                'frame_count': 'abc',
                'integration_minutes': {'x': 1},
                'filters': [{'filter': 'Ha', 'frame_count': 'abc', 'sub_exposure_seconds': 'x'}, 'junk'],
            }
        )
        assert group['frame_count'] == 0 and group['integration_minutes'] is None
        assert group['filters'] == [{'filter': 'Ha', 'frame_count': None, 'sub_exposure_seconds': None}]

    def test_out_of_range_numbers_become_unknown_and_totals_follow_the_rows(self):
        group = fits_import.clean_group_numbers(
            {
                'frame_count': 1e15,
                'integration_minutes': 1e15,
                'filters': [{'filter': 'Ha', 'frame_count': 4, 'sub_exposure_seconds': 300}],
            }
        )
        assert group['frame_count'] == 4 and group['integration_minutes'] == 20.0

    def test_plain_totals_without_rows_are_bounded(self):
        group = fits_import.clean_group_numbers({'frame_count': 1e15, 'integration_minutes': -3})
        assert group['frame_count'] is None and group['integration_minutes'] is None

    def test_a_non_numeric_count_completing_an_entry_does_not_fail(self, user):
        location = {'location_id': 'loc-1'}
        session = observation_sessions.create_session(
            user.user_id, user.username, {'date': '2026-10-04', 'location_id': 'loc-1'}
        )
        observation_sessions.add_entry(
            user.user_id, session['id'], {'name': 'M 31', 'catalogue': 'Messier', 'frame_count': 2}
        )
        preview = fits_import.build_preview(user.user_id, [_frame(filter='')], location, 'Europe/Paris', [])
        nights = _reviewed(preview, frame_count='abc', integration_minutes={'x': 1})
        nights[0]['groups'][0]['filters'] = [{'filter': '', 'frame_count': 'abc', 'sub_exposure_seconds': 300}]
        result = fits_import.apply_import(user.user_id, user.username, nights, location)
        assert result['updated_entries'] == 1
        entry = observation_sessions.get_session(user.user_id, session['id'])['entries'][0]
        assert entry['frame_count'] == 2


class TestNightsWithoutPreset:
    """A night logged away from every preset, or with no place, is found again on re-import."""

    @pytest.mark.parametrize('location', [{}, {'location_name': 'Remote Chile'}], ids=['no-place', 'typed-place'])
    def test_reimport_completes_the_same_night(self, user, location):
        frames = [_frame() for _ in range(3)]
        preview = fits_import.build_preview(user.user_id, frames, location, 'Europe/Paris', [])
        first = fits_import.apply_import(user.user_id, user.username, _reviewed(preview), location)
        preview = fits_import.build_preview(user.user_id, frames, location, 'Europe/Paris', [])
        assert preview['nights'][0]['existing_session_id'] == first['session_ids'][0]
        second = fits_import.apply_import(user.user_id, user.username, _reviewed(preview), location)
        assert second['created_entries'] == 0
        assert len(observation_sessions.get_user_sessions(user.user_id)) == 1

    def test_a_named_place_and_no_place_are_different_places(self):
        sessions = [{'id': 's1', 'location_name': 'Remote Chile', 'nights': [{'id': 'n1', 'date': '2026-10-04'}]}]
        assert fits_import.existing_nights(sessions, {}).get('2026-10-04') is None
        assert fits_import.existing_nights(sessions, {'location_name': 'remote chile'}).get('2026-10-04') is not None

    def test_a_preset_session_is_not_a_place_without_preset(self):
        sessions = [{'id': 's1', 'location_id': 'loc-1', 'nights': [{'id': 'n1', 'date': '2026-10-04'}]}]
        assert fits_import.existing_nights(sessions, {}).get('2026-10-04') is None


class TestMoonPerNight:
    def test_each_added_night_gets_the_moon_of_its_own_date(self, user):
        frames = [_frame(), _frame(date_obs='2026-10-10T21:00:00'), _frame(date_obs='2026-10-12T21:00:00')]
        preview = fits_import.build_preview(user.user_id, frames, {}, 'Europe/Paris', [])
        moons = {'2026-10-04': 85.0, '2026-10-10': 2.0, '2026-10-12': 10.0}
        result = fits_import.apply_import(user.user_id, user.username, _reviewed(preview), {}, moon_for=moons.get)
        session = observation_sessions.get_session(user.user_id, result['session_ids'][0])
        assert {night['date']: night['moon_illumination_percent'] for night in session['nights']} == moons


class TestLoggedEntries:
    """Entries of a session looked up by night and target."""

    SESSION = {
        'nights': [{'id': 'n1', 'date': '2026-10-03'}, {'id': 'n2', 'date': '2026-10-04'}],
        'entries': [
            {'id': 'first', 'night_id': 'n1', 'name': 'M 31', 'catalogue_aliases': {'OpenNGC': 'NGC 224'}},
            {'id': 'again', 'night_id': 'n1', 'name': 'NGC 224'},
            {'id': 'other night', 'night_id': 'n2', 'name': 'M 31'},
            {'id': 'no night', 'name': 'M 42', 'catalogue_group_id': 'orion'},
            'junk',
        ],
    }

    def _find(self, night_id: str, **target: Any) -> str | None:
        found = fits_import.LoggedEntries(self.SESSION).find(night_id, target)
        return found['id'] if found else None

    def test_the_first_entry_of_the_night_wins(self):
        assert self._find('n1', name='M 31') == 'first'
        assert self._find('n1', name='NGC 224') == 'first'
        assert self._find('n1', name='Andromeda', catalogue_aliases={'Messier': 'M31'}) == 'first'
        assert self._find('n2', name='M31') == 'other night'

    def test_an_entry_without_night_is_on_the_first_one(self):
        assert self._find('n1', name='Orion', catalogue_group_id='orion') == 'no night'
        assert self._find('n2', name='M 42') is None

    def test_unknown_or_nameless_target(self):
        assert self._find('n1', name='M 33') is None
        assert self._find('n1', name='') is None

    def test_an_added_entry_is_found(self):
        """Two groups of one import on the same target and night, from two cameras, make one entry."""
        entries = fits_import.LoggedEntries({'nights': [], 'entries': []})
        entry = {'id': 'new', 'night_id': 'n1', 'name': 'M 33'}
        entries.add(entry)
        assert entries.find('n1', {'name': 'M33'}) is entry


class TestLargeImport:
    def test_each_logged_entry_is_read_once(self, user, monkeypatch):
        """The work grows with the log plus the import, not with one times the other."""
        session = observation_sessions.create_session(user.user_id, user.username, {'date': '2026-10-04'})
        data = observation_sessions.load_user_sessions(user.user_id)
        night_id = session['nights'][0]['id']
        data['sessions'][0]['entries'] = [
            observation_sessions.build_entry({'night_id': night_id, 'name': f'Logged {number}'})
            for number in range(200)
        ]
        assert observation_sessions.save_user_sessions(user.user_id, data)
        reads = []
        target_keys = fits_import.wishlist.target_keys
        monkeypatch.setattr(
            fits_import.wishlist, 'target_keys', lambda *args: reads.append(args[0]) or target_keys(*args)
        )
        night = {
            'date': '2026-10-04',
            'existing_session_id': session['id'],
            'existing_night_id': night_id,
            'groups': [{'target': {'name': f'New {number}'}, 'frame_count': 1} for number in range(100)],
        }
        result = fits_import.apply_import(user.user_id, user.username, [night], {})
        assert result['created_entries'] == 100
        assert len(reads) <= 200 + 2 * 100

    def test_size_of_an_import(self, monkeypatch):
        """Nights, targets and filter rows are each limited; what is not one does not count."""
        nights = [{'groups': [{'filters': [{}, {}]}, {'filters': 'x'}, 'junk']}, {'groups': None}, 'junk']
        fits_import.check_size(nights)
        for limit, enough in (('MAX_NIGHTS', 3), ('MAX_GROUPS', 2), ('MAX_FILTER_ROWS', 2)):
            with monkeypatch.context() as patched:
                patched.setattr(fits_import, limit, enough)
                fits_import.check_size(nights)
                patched.setattr(fits_import, limit, enough - 1)
                with pytest.raises(fits_import.ImportError_) as error:
                    fits_import.check_size(nights)
                assert error.value.code == 'import_too_large'
