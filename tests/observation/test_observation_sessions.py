"""Tests for the Observation Log storage module (backend/observation/observation_sessions.py)."""

import json
import os
import tempfile
import uuid

import pytest

from db import documents
from observation import observation_sessions
from utils.i18n_utils import I18nManager


@pytest.fixture
def temp_data_dir(monkeypatch):
    """Point the Observation Log storage at an isolated temporary directory."""
    with tempfile.TemporaryDirectory() as tmpdir:
        monkeypatch.setattr(
            observation_sessions, 'OBSERVATION_SESSIONS_DIR', os.path.join(tmpdir, 'observation_sessions')
        )
        yield tmpdir


@pytest.fixture
def user_id():
    return str(uuid.uuid4())


def _store(user_id, value):
    """Write the stored sessions directly, bypassing save validation."""
    documents.put_document(user_id, observation_sessions.SESSIONS_KIND, value)


def _create_session(user_id, **overrides):
    payload = {'date': '2026-07-14'}
    payload.update(overrides)
    return observation_sessions.create_session(user_id, 'tester', payload)


class TestCoercionHelpers:
    """Direct tests for the numeric coercion helpers shared by sessions and entries."""

    def test_coerce_optional_float_unparseable_returns_none(self):
        assert observation_sessions._coerce_optional_float('not-a-number') is None

    def test_coerce_optional_float_below_minimum_returns_none(self):
        assert observation_sessions._coerce_optional_float(-5, minimum=0) is None

    def test_coerce_optional_int_unparseable_returns_none(self):
        assert observation_sessions._coerce_optional_int('not-a-number') is None

    def test_coerce_optional_int_below_minimum_returns_none(self):
        assert observation_sessions._coerce_optional_int(-1, minimum=0) is None


class TestStorage:
    """Directory handling, load/save round-trips and write safety."""

    def test_ensure_directories(self, temp_data_dir):
        """The attachments directory is created on demand."""
        observation_sessions.ensure_observation_sessions_directories()
        assert os.path.isdir(observation_sessions.attachments_dir())

    def test_load_empty_returns_default_payload(self, temp_data_dir, user_id):
        """Loading a user with nothing stored yields an empty, well-formed payload."""
        data = observation_sessions.load_user_sessions(user_id, username='tester')
        assert data['username'] == 'tester'
        assert data['sessions'] == []
        assert 'created_at' in data

    def test_save_and_reload_round_trip(self, temp_data_dir, user_id):
        """A saved payload reloads with the same sessions."""
        data = observation_sessions.load_user_sessions(user_id, username='tester')
        data['sessions'].append({'id': 'abc', 'nights': [{'id': 'n1', 'date': '2026-01-02'}], 'entries': []})
        assert observation_sessions.save_user_sessions(user_id, data, username='tester') is True

        reloaded = observation_sessions.load_user_sessions(user_id)
        assert len(reloaded['sessions']) == 1
        assert reloaded['sessions'][0]['id'] == 'abc'

    def test_non_dict_root_returns_default_payload(self, temp_data_dir, user_id):
        """A stored value whose root is not an object is treated as empty."""
        _store(user_id, [1, 2, 3])
        assert observation_sessions.load_user_sessions(user_id)['sessions'] == []

    def test_username_change_is_persisted_on_load(self, temp_data_dir, user_id):
        """Loading with a new username rewrites the stored metadata."""
        _create_session(user_id)
        observation_sessions.load_user_sessions(user_id, username='renamed')
        assert observation_sessions.load_user_sessions(user_id)['username'] == 'renamed'

    def test_save_rejects_invalid_payload_and_keeps_the_previous_one(self, temp_data_dir, user_id):
        """A payload failing validation leaves the stored sessions intact."""
        _create_session(user_id)
        good = observation_sessions.load_user_sessions(user_id)

        broken = json.loads(json.dumps(good))
        broken['sessions'] = [{'date': '2026-01-01'}]  # missing 'id'
        assert observation_sessions.save_user_sessions(user_id, broken) is False

        assert len(observation_sessions.load_user_sessions(user_id)['sessions']) == 1

    def test_read_error_returns_default_payload(self, temp_data_dir, user_id, monkeypatch):
        """An error while reading degrades gracefully to an empty payload rather than propagating."""
        _create_session(user_id)

        def _raise(*args, **kwargs):
            raise RuntimeError('unexpected read failure')

        monkeypatch.setattr(documents, 'get_document', _raise)
        assert observation_sessions.load_user_sessions(user_id)['sessions'] == []

    def test_storage_error_fails_the_save(self, temp_data_dir, user_id, monkeypatch):
        def _raise(*args, **kwargs):
            raise OSError('disk full')

        monkeypatch.setattr(documents, 'put_document', _raise)
        data = {'username': 'tester', 'sessions': []}
        assert observation_sessions.save_user_sessions(user_id, data) is False

    def test_non_list_sessions_field_is_reset(self, temp_data_dir, user_id):
        """A stored value whose 'sessions' isn't a list is treated as empty."""
        _store(user_id, {'username': 'tester', 'sessions': 'not-a-list'})
        assert observation_sessions.load_user_sessions(user_id)['sessions'] == []

    def test_invalid_first_save_stores_nothing(self, temp_data_dir, user_id):
        bad_data = {'username': 'tester', 'sessions': [{'date': '2026-01-01'}]}  # missing 'id'
        assert observation_sessions.save_user_sessions(user_id, bad_data, username='tester') is False
        assert documents.get_document(user_id, observation_sessions.SESSIONS_KIND) is None


class TestValidation:
    """validate_sessions_data contract."""

    def test_valid_document(self, temp_data_dir, user_id):
        """A document written by save_user_sessions validates."""
        _create_session(user_id)
        stored = documents.get_document(user_id, observation_sessions.SESSIONS_KIND)
        assert observation_sessions.validate_sessions_data(stored) == (True, '')

    @pytest.mark.parametrize(
        'payload, expected_fragment',
        [
            ([], 'not a dictionary'),
            ({'sessions': []}, 'username'),
            ({'username': 'x'}, 'sessions'),
            ({'username': 'x', 'sessions': ['nope']}, 'must be an object'),
            ({'username': 'x', 'sessions': [{'nights': [{'id': 'n1', 'date': 'd'}]}]}, "missing 'id'"),
            ({'username': 'x', 'sessions': [{'id': 'a'}]}, "missing 'nights'"),
            ({'username': 'x', 'sessions': [{'id': 'a', 'nights': []}]}, "missing 'nights'"),
            ({'username': 'x', 'sessions': [{'id': 'a', 'nights': [{'id': 'n1'}]}]}, 'invalid night entry'),
            (
                {
                    'username': 'x',
                    'sessions': [{'id': 'a', 'nights': [{'id': 'n1', 'date': 'd'}], 'entries': 'no'}],
                },
                "invalid 'entries'",
            ),
            (
                {
                    'username': 'x',
                    'sessions': [
                        {
                            'id': 'a',
                            'nights': [{'id': 'n1', 'date': 'd'}],
                            'entries': [{'id': 'e1', 'night_id': 'unknown-night'}],
                        }
                    ],
                },
                'unknown night',
            ),
            (
                {
                    'username': 'x',
                    'sessions': [{'id': 'a', 'nights': [{'id': 'n1', 'date': 'd'}], 'attachments': 'no'}],
                },
                "invalid 'attachments'",
            ),
        ],
    )
    def test_invalid_payloads(self, payload, expected_fragment):
        """Each structural defect is reported with a descriptive message."""
        is_valid, message = observation_sessions.validate_sessions_data(payload)
        assert is_valid is False
        assert expected_fragment in message


class TestSessionCrud:
    """create/get/update/delete of sessions."""

    def test_create_session_defaults(self, temp_data_dir, user_id):
        """A minimal session gets every optional field explicitly nulled, seeded with
        exactly one night."""
        session = _create_session(user_id)
        assert session is not None
        assert len(session['nights']) == 1
        night = session['nights'][0]
        assert night['date'] == '2026-07-14'
        assert session['entries'] == []
        assert session['notes'] == ''
        for field in ('location_id', 'combination_id'):
            assert session[field] is None
        for field in ('start_time', 'end_time', 'sqm', 'seeing', 'transparency', 'moon_illumination_percent'):
            assert night[field] is None

    def test_create_session_requires_date(self, temp_data_dir, user_id):
        """A session without a date is refused."""
        assert observation_sessions.create_session(user_id, 'tester', {'notes': 'no date'}) is None

    def test_create_session_normalizes_fields(self, temp_data_dir, user_id):
        """Numeric fields are coerced and out-of-range values dropped - sqm/seeing/
        transparency land on the seeded first night, location/notes stay session-level."""
        session = _create_session(
            user_id,
            sqm='21.3',
            seeing='3',
            transparency=99,  # outside the 1-8 scale
            location_latitude='48.85',
            location_longitude='400',  # outside -180..180
            notes='  clear night  ',
        )
        night = session['nights'][0]
        assert night['sqm'] == pytest.approx(21.3)
        assert night['seeing'] == 3
        assert night['transparency'] is None
        assert session['location_latitude'] == pytest.approx(48.85)
        assert session['location_longitude'] is None
        assert session['notes'] == 'clear night'

    def test_create_session_coerces_location_elevation(self, temp_data_dir, user_id):
        """location_elevation goes through the same unranged float coercion as the
        other location fields."""
        session = _create_session(user_id, location_elevation='900')
        assert session['location_elevation'] == pytest.approx(900.0)

    def test_get_session(self, temp_data_dir, user_id):
        """A session can be fetched by id, and an unknown id yields None."""
        session = _create_session(user_id)
        assert observation_sessions.get_session(user_id, session['id'])['nights'][0]['date'] == '2026-07-14'
        assert observation_sessions.get_session(user_id, 'missing') is None

    def test_get_user_sessions_newest_date_first(self, temp_data_dir, user_id):
        """The list is ordered by observation date (the earliest night), most recent first."""
        _create_session(user_id, date='2026-01-05')
        _create_session(user_id, date='2026-03-20')
        _create_session(user_id, date='2026-02-11')

        dates = [session['nights'][0]['date'] for session in observation_sessions.get_user_sessions(user_id)]
        assert dates == ['2026-03-20', '2026-02-11', '2026-01-05']

    def test_update_session(self, temp_data_dir, user_id):
        """Session ("trip") level fields are updated and the timestamp refreshed - date/
        seeing/etc. are night-level now and untouched by a plain session update."""
        session = _create_session(user_id)
        updated = observation_sessions.update_session(
            user_id, session['id'], {'notes': 'fog rolled in', 'location_name': 'Backyard'}
        )
        assert updated['notes'] == 'fog rolled in'
        assert updated['location_name'] == 'Backyard'
        assert updated['updated_at'] >= session['updated_at']
        # Unrelated to the update - the seeded night is untouched.
        assert updated['nights'][0]['date'] == '2026-07-14'

    def test_update_session_ignores_unknown_and_frozen_fields(self, temp_data_dir, user_id):
        """Only whitelisted fields are writable; ids and entries are not."""
        session = _create_session(user_id)
        updated = observation_sessions.update_session(
            user_id, session['id'], {'id': 'hacked', 'entries': ['nope'], 'unknown': 1}
        )
        assert updated['id'] == session['id']
        assert updated['entries'] == []
        assert 'unknown' not in updated

    def test_update_session_ignores_night_level_fields(self, temp_data_dir, user_id):
        """date/sqm/seeing/... moved to nights[] - a session update silently ignores
        them rather than erroring, since they're just not in SESSION_UPDATABLE_FIELDS
        anymore."""
        session = _create_session(user_id)
        updated = observation_sessions.update_session(user_id, session['id'], {'date': '2099-01-01', 'seeing': 1})
        assert updated['nights'][0]['date'] == '2026-07-14'
        assert updated['nights'][0]['seeing'] is None

    def test_update_night_keeps_previous_date_when_cleared(self, temp_data_dir, user_id):
        """Blanking a night's date would break sorting/validation, so the old value is kept."""
        session = _create_session(user_id)
        night_id = session['nights'][0]['id']
        updated = observation_sessions.update_night(user_id, session['id'], night_id, {'date': '   '})
        assert updated['date'] == '2026-07-14'

    def test_update_night(self, temp_data_dir, user_id):
        """A night's conditions/notes are independently updatable."""
        session = _create_session(user_id)
        night_id = session['nights'][0]['id']
        updated = observation_sessions.update_night(
            user_id,
            session['id'],
            night_id,
            {'seeing': 5, 'start_time': '2026-07-14T22:10:00', 'notes': 'windy', 'sqm': 21.1},
        )
        assert updated['seeing'] == 5
        assert updated['start_time'] == '2026-07-14T22:10:00'
        assert updated['notes'] == 'windy'
        assert updated['sqm'] == pytest.approx(21.1)

    def test_update_night_missing_session_or_night(self, temp_data_dir, user_id):
        session = _create_session(user_id)
        assert observation_sessions.update_night(user_id, session['id'], 'missing', {'notes': 'x'}) is None
        assert observation_sessions.update_night(user_id, 'missing', 'missing', {'notes': 'x'}) is None

    def test_update_night_returns_none_when_save_fails(self, temp_data_dir, user_id, monkeypatch):
        session = _create_session(user_id)
        night_id = session['nights'][0]['id']
        monkeypatch.setattr(observation_sessions, 'save_user_sessions', lambda *a, **k: False)
        assert observation_sessions.update_night(user_id, session['id'], night_id, {'notes': 'x'}) is None

    def test_add_night(self, temp_data_dir, user_id):
        """A second night can be added to an existing session."""
        session = _create_session(user_id, date='2026-07-14')
        night = observation_sessions.add_night(user_id, session['id'], {'date': '2026-07-15', 'seeing': 2})
        assert night is not None
        assert night['date'] == '2026-07-15'
        assert night['seeing'] == 2

        reloaded = observation_sessions.get_session(user_id, session['id'])
        assert [n['date'] for n in reloaded['nights']] == ['2026-07-14', '2026-07-15']

    def test_add_night_requires_date(self, temp_data_dir, user_id):
        session = _create_session(user_id)
        assert observation_sessions.add_night(user_id, session['id'], {'notes': 'no date'}) is None

    def test_add_night_missing_session(self, temp_data_dir, user_id):
        """The lookup loop must skip past a real, non-matching session before concluding
        the target one doesn't exist."""
        _create_session(user_id)
        assert observation_sessions.add_night(user_id, 'missing', {'date': '2026-07-15'}) is None

    def test_add_night_returns_none_when_save_fails(self, temp_data_dir, user_id, monkeypatch):
        session = _create_session(user_id)
        monkeypatch.setattr(observation_sessions, 'save_user_sessions', lambda *a, **k: False)
        assert observation_sessions.add_night(user_id, session['id'], {'date': '2026-07-15'}) is None

    def test_delete_night_refuses_last_remaining_night(self, temp_data_dir, user_id):
        session = _create_session(user_id)
        night_id = session['nights'][0]['id']
        assert observation_sessions.delete_night(user_id, session['id'], night_id) is False

    def test_delete_night(self, temp_data_dir, user_id):
        session = _create_session(user_id, date='2026-07-14')
        second_night = observation_sessions.add_night(user_id, session['id'], {'date': '2026-07-15'})

        assert observation_sessions.delete_night(user_id, session['id'], second_night['id']) is True
        reloaded = observation_sessions.get_session(user_id, session['id'])
        assert len(reloaded['nights']) == 1
        assert reloaded['nights'][0]['date'] == '2026-07-14'

    def test_delete_night_refuses_when_entries_still_reference_it(self, temp_data_dir, user_id):
        """Matches this app's established delete-guard convention - move or delete the
        entries first rather than leaving a dangling night_id behind."""
        session = _create_session(user_id, date='2026-07-14')
        second_night = observation_sessions.add_night(user_id, session['id'], {'date': '2026-07-15'})
        observation_sessions.add_entry(user_id, session['id'], {'name': 'M31', 'night_id': second_night['id']})

        assert observation_sessions.delete_night(user_id, session['id'], second_night['id']) is False

    def test_delete_night_unknown_ids(self, temp_data_dir, user_id):
        session = _create_session(user_id, date='2026-07-14')
        observation_sessions.add_night(user_id, session['id'], {'date': '2026-07-15'})
        assert observation_sessions.delete_night(user_id, session['id'], 'missing') is False
        assert observation_sessions.delete_night(user_id, 'missing', 'missing') is False

    def test_update_missing_session(self, temp_data_dir, user_id):
        """Updating an unknown session yields None."""
        assert observation_sessions.update_session(user_id, 'missing', {'notes': 'x'}) is None

    def test_delete_session(self, temp_data_dir, user_id):
        """Deleting removes the session; deleting again reports failure."""
        session = _create_session(user_id)
        assert observation_sessions.delete_session(user_id, session['id']) is True
        assert observation_sessions.get_session(user_id, session['id']) is None
        assert observation_sessions.delete_session(user_id, session['id']) is False

    def test_create_session_returns_none_when_save_fails(self, temp_data_dir, user_id, monkeypatch):
        monkeypatch.setattr(observation_sessions, 'save_user_sessions', lambda *a, **k: False)
        assert observation_sessions.create_session(user_id, 'tester', {'date': '2026-07-14'}) is None

    def test_update_session_skips_non_matching_sessions(self, temp_data_dir, user_id):
        """The update loop must skip past sessions that aren't the target one."""
        first = _create_session(user_id, date='2026-01-01')
        second = _create_session(user_id, date='2026-01-02')
        updated = observation_sessions.update_session(user_id, second['id'], {'notes': 'second'})
        assert updated['id'] == second['id']
        assert updated['notes'] == 'second'
        assert observation_sessions.get_session(user_id, first['id'])['notes'] == ''

    def test_update_session_returns_none_when_save_fails(self, temp_data_dir, user_id, monkeypatch):
        session = _create_session(user_id)
        monkeypatch.setattr(observation_sessions, 'save_user_sessions', lambda *a, **k: False)
        assert observation_sessions.update_session(user_id, session['id'], {'notes': 'x'}) is None

    def test_get_night_without_a_night_id_is_none(self):
        assert observation_sessions.get_night({'nights': [{'id': 'n1'}]}, None) is None
        assert observation_sessions.get_night({'nights': [{'id': 'n1'}]}, '') is None

    def test_get_night_unknown_id_is_none(self):
        assert observation_sessions.get_night({'nights': [{'id': 'n1'}]}, 'not-n1') is None

    def test_session_date_range_with_no_nights_is_a_pair_of_empty_strings(self):
        assert observation_sessions.session_date_range({'nights': []}) == ('', '')


class TestFrozenEquipment:
    """The combination name and equipment snapshot stay as recorded while the combination is the same."""

    _SNAPSHOT = {'combination_name': 'Rig', 'image_scale_arcsec_per_px': 1.0}

    def test_session_keeps_its_snapshot_for_the_same_combination(self, temp_data_dir, user_id):
        """Re-saving the same combination never replaces the recorded equipment."""
        session = _create_session(
            user_id, combination_id='c1', combination_name='Rig', equipment_snapshot=self._SNAPSHOT
        )
        updated = observation_sessions.update_session(
            user_id,
            session['id'],
            {'combination_id': 'c1', 'combination_name': 'Renamed', 'equipment_snapshot': {'new': 1}, 'notes': 'n'},
        )
        assert updated['combination_name'] == 'Rig'
        assert updated['equipment_snapshot'] == self._SNAPSHOT
        assert updated['notes'] == 'n'

    def test_session_snapshot_follows_a_new_combination(self, temp_data_dir, user_id):
        """Another combination brings its own name and snapshot."""
        session = _create_session(
            user_id, combination_id='c1', combination_name='Rig', equipment_snapshot=self._SNAPSHOT
        )
        updated = observation_sessions.update_session(
            user_id,
            session['id'],
            {'combination_id': 'c2', 'combination_name': 'Other', 'equipment_snapshot': {'combination_name': 'Other'}},
        )
        assert updated['combination_name'] == 'Other'
        assert updated['equipment_snapshot'] == {'combination_name': 'Other'}

    def test_update_without_combination_leaves_equipment_alone(self, temp_data_dir, user_id):
        """An update that does not mention the combination cannot touch its frozen fields."""
        session = _create_session(
            user_id, combination_id='c1', combination_name='Rig', equipment_snapshot=self._SNAPSHOT
        )
        updated = observation_sessions.update_session(user_id, session['id'], {'equipment_snapshot': None})
        assert updated['equipment_snapshot'] == self._SNAPSHOT

    def test_snapshot_must_be_a_dict(self, temp_data_dir, user_id):
        """A snapshot that is not a dict is stored as None."""
        session = _create_session(user_id, combination_id='c1', equipment_snapshot='not a snapshot')
        assert session['equipment_snapshot'] is None
        entry = observation_sessions.add_entry(user_id, session['id'], {'name': 'M42', 'equipment_snapshot': [1]})
        assert entry['equipment_snapshot'] is None

    def test_entry_keeps_its_snapshot_for_the_same_override(self, temp_data_dir, user_id):
        """An entry override follows the same rule as the session."""
        session = _create_session(user_id)
        entry = observation_sessions.add_entry(
            user_id,
            session['id'],
            {'name': 'M42', 'combination_id': 'c1', 'combination_name': 'Rig', 'equipment_snapshot': self._SNAPSHOT},
        )
        kept = observation_sessions.update_entry(
            user_id, session['id'], entry['id'], {'combination_id': 'c1', 'equipment_snapshot': None, 'rating': 3}
        )
        assert kept['equipment_snapshot'] == self._SNAPSHOT
        assert kept['rating'] == 3
        changed = observation_sessions.update_entry(
            user_id, session['id'], entry['id'], {'combination_id': 'c2', 'equipment_snapshot': {'x': 1}}
        )
        assert changed['equipment_snapshot'] == {'x': 1}


class TestFilterBreakdown:
    """The optional per-filter breakdown of an entry, and the totals derived from it."""

    _ROWS = [
        {'filter': 'Ha', 'frame_count': 20, 'sub_exposure_seconds': 300},
        {'filter': 'OIII', 'frame_count': 15, 'sub_exposure_seconds': 300},
    ]

    def test_entry_without_breakdown_keeps_its_own_totals(self, temp_data_dir, user_id):
        """No breakdown: the aggregate fields stay exactly as entered, and the breakdown is empty."""
        session = _create_session(user_id)
        entry = observation_sessions.add_entry(
            user_id, session['id'], {'name': 'M42', 'frame_count': 7, 'integration_minutes': 99}
        )
        assert entry['filter_breakdown'] == []
        assert entry['frame_count'] == 7
        assert entry['integration_minutes'] == 99

    def test_breakdown_derives_the_entry_totals(self, temp_data_dir, user_id):
        """Frames and integration are the sums of the rows, overriding the values sent."""
        session = _create_session(user_id)
        entry = observation_sessions.add_entry(
            user_id,
            session['id'],
            {'name': 'NGC 7000', 'filter_breakdown': self._ROWS, 'frame_count': 1, 'integration_minutes': 1},
        )
        assert [row['filter'] for row in entry['filter_breakdown']] == ['Ha', 'OIII']
        assert entry['frame_count'] == 35
        assert entry['sub_exposure_seconds'] == 300
        assert entry['integration_minutes'] == 175

    def test_mixed_sub_exposures_leave_no_single_sub_exposure(self, temp_data_dir, user_id):
        """Rows with different sub-exposures have no common value: it is stored as None."""
        session = _create_session(user_id)
        entry = observation_sessions.add_entry(
            user_id,
            session['id'],
            {
                'name': 'M31',
                'sub_exposure_seconds': 60,
                'filter_breakdown': [
                    {'filter': 'L', 'frame_count': 100, 'sub_exposure_seconds': 60},
                    {'filter': 'R', 'frame_count': 13, 'sub_exposure_seconds': 30},
                ],
            },
        )
        assert entry['sub_exposure_seconds'] is None
        assert entry['frame_count'] == 113
        assert entry['integration_minutes'] == 106.5

    def test_incomplete_and_invalid_rows_are_dropped(self, temp_data_dir, user_id):
        """A row without a name, with no frames or a non-positive sub-exposure is not kept."""
        session = _create_session(user_id)
        entry = observation_sessions.add_entry(
            user_id,
            session['id'],
            {
                'name': 'M42',
                'filter_breakdown': [
                    {'filter': '', 'frame_count': 5, 'sub_exposure_seconds': 60},
                    {'filter': 'Ha', 'frame_count': 0, 'sub_exposure_seconds': 60},
                    {'filter': 'Ha', 'frame_count': 5, 'sub_exposure_seconds': 0},
                    {'filter': 'Ha', 'frame_count': 'x', 'sub_exposure_seconds': 60},
                    'not a row',
                    {'filter': '  SII  ', 'frame_count': '4', 'sub_exposure_seconds': '120.5'},
                ],
            },
        )
        [row] = entry['filter_breakdown']
        assert {key: row[key] for key in ('filter', 'filter_id', 'frame_count', 'sub_exposure_seconds')} == {
            'filter': 'SII',
            'filter_id': None,
            'frame_count': 4,
            'sub_exposure_seconds': 120.5,
        }
        assert row['id']

    def test_breakdown_is_bounded(self, temp_data_dir, user_id):
        """Row count, filter name length and the numeric ranges are capped."""
        session = _create_session(user_id)
        too_many = [{'filter': f'F{i}', 'frame_count': 1, 'sub_exposure_seconds': 1} for i in range(50)]
        entry = observation_sessions.add_entry(user_id, session['id'], {'name': 'M42', 'filter_breakdown': too_many})
        assert len(entry['filter_breakdown']) == observation_sessions.FILTER_BREAKDOWN_MAX_ROWS

        rows = observation_sessions._coerce_filter_breakdown(
            [
                {'filter': 'x' * 200, 'frame_count': 1, 'sub_exposure_seconds': 1},
                {'filter': 'Ha', 'frame_count': 10**9, 'sub_exposure_seconds': 1},
                {'filter': 'Ha', 'frame_count': 1, 'sub_exposure_seconds': 10**9},
            ]
        )
        assert [(row['filter'], row['frame_count'], row['sub_exposure_seconds']) for row in rows] == [
            ('x' * observation_sessions.FILTER_NAME_MAX_LENGTH, 1, 1.0)
        ]

    def test_breakdown_that_is_not_a_list_is_empty(self):
        """Anything but a list normalizes to an empty breakdown."""
        assert observation_sessions._coerce_filter_breakdown({'filter': 'Ha'}) == []
        assert observation_sessions._coerce_filter_breakdown(None) == []

    def test_update_sets_and_keeps_the_totals_in_step(self, temp_data_dir, user_id):
        """Setting a breakdown on update derives the totals, and a later update of the
        aggregate fields alone cannot make them disagree with the breakdown."""
        session = _create_session(user_id)
        entry = observation_sessions.add_entry(user_id, session['id'], {'name': 'M42', 'frame_count': 3})
        updated = observation_sessions.update_entry(
            user_id, session['id'], entry['id'], {'filter_breakdown': self._ROWS}
        )
        assert updated['frame_count'] == 35
        again = observation_sessions.update_entry(user_id, session['id'], entry['id'], {'frame_count': 2, 'rating': 4})
        assert again['frame_count'] == 35
        assert again['integration_minutes'] == 175
        assert again['rating'] == 4

    def test_clearing_the_breakdown_frees_the_totals(self, temp_data_dir, user_id):
        """An empty breakdown hands the aggregate fields back to manual entry."""
        session = _create_session(user_id)
        entry = observation_sessions.add_entry(user_id, session['id'], {'name': 'M42', 'filter_breakdown': self._ROWS})
        cleared = observation_sessions.update_entry(
            user_id, session['id'], entry['id'], {'filter_breakdown': [], 'frame_count': 9, 'integration_minutes': 30}
        )
        assert cleared['filter_breakdown'] == []
        assert cleared['frame_count'] == 9
        assert cleared['integration_minutes'] == 30

    def test_breakdown_round_trips_through_storage(self, temp_data_dir, user_id):
        """The breakdown is read back from the database exactly as saved."""
        session = _create_session(user_id)
        entry = observation_sessions.add_entry(user_id, session['id'], {'name': 'M42', 'filter_breakdown': self._ROWS})
        stored = observation_sessions.get_session(user_id, session['id'])
        stored_entry = next(item for item in stored['entries'] if item['id'] == entry['id'])
        assert stored_entry['filter_breakdown'] == entry['filter_breakdown']

    def test_breakdown_rows_are_stored_in_their_own_table(self, temp_data_dir, user_id):
        """Each row is one row of observation_entry_filters, with its query columns filled."""
        from sqlalchemy import select

        from db import schema
        from db.engine import read

        session = _create_session(user_id)
        rows = [{**self._ROWS[0], 'filter_id': 'flt-1'}, self._ROWS[1]]
        observation_sessions.add_entry(user_id, session['id'], {'name': 'M42', 'filter_breakdown': rows})
        table = schema.observation_entry_filters
        with read() as conn:
            stored = conn.execute(
                select(table.c.filter, table.c.filter_id, table.c.frame_count, table.c.sub_exposure_seconds)
                .where(table.c.user_id == user_id)
                .order_by(table.c.position)
            ).all()
        assert [tuple(row) for row in stored] == [('Ha', 'flt-1', 20, 300.0), ('OIII', None, 15, 300.0)]

    def test_row_id_and_filter_link_survive_an_update(self, temp_data_dir, user_id):
        """A row sent back with its id keeps it, and its equipment link is stored as given."""
        session = _create_session(user_id)
        entry = observation_sessions.add_entry(
            user_id, session['id'], {'name': 'M42', 'filter_breakdown': [{**self._ROWS[0], 'filter_id': 'flt-1'}]}
        )
        [row] = entry['filter_breakdown']
        updated = observation_sessions.update_entry(
            user_id, session['id'], entry['id'], {'filter_breakdown': [{**row, 'frame_count': 30}]}
        )
        [updated_row] = updated['filter_breakdown']
        assert updated_row['id'] == row['id']
        assert updated_row['filter_id'] == 'flt-1'
        assert updated['frame_count'] == 30

    def test_pdf_shows_a_placeholder_for_a_picture_too_costly_to_decode(self, tmp_path):
        """The export goes on with "No photo" in the place of that one picture."""
        from matplotlib.figure import Figure
        from PIL import Image

        from tests.utils.picture_files import png_announcing

        costly = tmp_path / 'huge.png'
        costly.write_bytes(png_announcing(20_000, 20_000))
        ok = tmp_path / 'ok.png'
        Image.new('RGB', (2000, 1000), 'navy').save(ok)
        figure = Figure()
        for path, images, texts in ((costly, [], ['No photo']), (ok, [(450, 900, 3)], [])):
            axes = figure.add_subplot()
            observation_sessions._pdf_draw_thumbnail(axes, str(path), lambda _key, **_values: '')
            assert [image.get_array().shape for image in axes.images] == images
            assert [text.get_text() for text in axes.texts] == texts

    def test_pdf_lists_the_breakdown(self, monkeypatch):
        """The session PDF writes one "filter frames x sub-exposure" item per row."""
        import matplotlib

        matplotlib.use('Agg', force=True)
        written: list[str] = []
        original = observation_sessions._pdf_text

        def recording(target, *args, **kwargs):
            if len(args) >= 3 and isinstance(args[2], str):
                written.append(args[2])
            return original(target, *args, **kwargs)

        monkeypatch.setattr(observation_sessions, '_pdf_text', recording)
        session = {
            'id': 's1',
            'nights': [{'id': 'n1', 'date': '2026-07-14'}],
            'entries': [{'id': 'e1', 'name': 'NGC 7000', 'night_id': 'n1', 'filter_breakdown': self._ROWS}],
        }
        result = observation_sessions.generate_session_pdf(session, {}, I18nManager('en'))
        assert result.getvalue().startswith(b'%PDF')
        assert any('Ha 20x300s, OIII 15x300s' in text for text in written)


class TestAttachments:
    """add/delete of session-level file attachments (v1.3.1)."""

    def test_new_session_has_empty_attachments(self, temp_data_dir, user_id):
        session = _create_session(user_id)
        assert session['attachments'] == []

    def test_attachments_dir_is_a_subdirectory_of_the_sessions_dir(self, temp_data_dir):
        assert observation_sessions.attachments_dir() == os.path.join(
            observation_sessions.OBSERVATION_SESSIONS_DIR, 'attachments'
        )

    def test_ensure_directories_creates_attachments_subdir(self, temp_data_dir):
        observation_sessions.ensure_observation_sessions_directories()
        assert os.path.isdir(observation_sessions.attachments_dir())

    def test_add_attachment(self, temp_data_dir, user_id):
        session = _create_session(user_id)
        attachment = observation_sessions.add_attachment(
            user_id, session['id'], 'abc.jpg', 'guiding-graph.jpg', 'image/jpeg'
        )
        assert attachment is not None
        assert attachment['filename'] == 'abc.jpg'
        assert attachment['original_name'] == 'guiding-graph.jpg'
        assert attachment['content_type'] == 'image/jpeg'

        reloaded = observation_sessions.get_session(user_id, session['id'])
        assert [a['id'] for a in reloaded['attachments']] == [attachment['id']]

    def test_add_attachment_missing_session(self, temp_data_dir, user_id):
        """The lookup loop must skip past a real, non-matching session before concluding
        the target one doesn't exist."""
        _create_session(user_id)
        assert observation_sessions.add_attachment(user_id, 'missing', 'a.jpg', 'a.jpg', 'image/jpeg') is None

    def test_add_attachment_returns_none_when_save_fails(self, temp_data_dir, user_id, monkeypatch):
        session = _create_session(user_id)
        monkeypatch.setattr(observation_sessions, 'save_user_sessions', lambda *a, **k: False)
        assert observation_sessions.add_attachment(user_id, session['id'], 'a.jpg', 'a.jpg', 'image/jpeg') is None

    def test_delete_attachment_removes_metadata_and_file(self, temp_data_dir, user_id):
        session = _create_session(user_id)
        attachment = observation_sessions.add_attachment(user_id, session['id'], 'abc.jpg', 'a.jpg', 'image/jpeg')

        file_path = os.path.join(observation_sessions.attachments_dir(), 'abc.jpg')
        observation_sessions.ensure_observation_sessions_directories()
        with open(file_path, 'wb') as file_obj:
            file_obj.write(b'fake image bytes')

        assert observation_sessions.delete_attachment(user_id, session['id'], attachment['id']) is True
        assert not os.path.exists(file_path)
        reloaded = observation_sessions.get_session(user_id, session['id'])
        assert reloaded['attachments'] == []

    def test_delete_attachment_file_removal_error_still_removes_metadata(self, temp_data_dir, user_id, monkeypatch):
        """A file that cannot be removed is logged; the attachment entry still goes."""
        session = _create_session(user_id)
        attachment = observation_sessions.add_attachment(user_id, session['id'], 'abc.jpg', 'a.jpg', 'image/jpeg')
        observation_sessions.ensure_observation_sessions_directories()
        with open(os.path.join(observation_sessions.attachments_dir(), 'abc.jpg'), 'wb') as file_obj:
            file_obj.write(b'fake image bytes')

        def failing_remove(path):
            raise PermissionError('locked')

        monkeypatch.setattr(observation_sessions.os, 'remove', failing_remove)
        assert observation_sessions.delete_attachment(user_id, session['id'], attachment['id']) is True
        assert observation_sessions.get_session(user_id, session['id'])['attachments'] == []

    def test_delete_attachment_missing_file_on_disk_still_removes_metadata(self, temp_data_dir, user_id):
        """The file was already gone (manual cleanup, etc.) - the metadata is still removed."""
        session = _create_session(user_id)
        attachment = observation_sessions.add_attachment(user_id, session['id'], 'abc.jpg', 'a.jpg', 'image/jpeg')
        assert observation_sessions.delete_attachment(user_id, session['id'], attachment['id']) is True

    def test_delete_unknown_attachment(self, temp_data_dir, user_id):
        session = _create_session(user_id)
        assert observation_sessions.delete_attachment(user_id, session['id'], 'missing') is False
        assert observation_sessions.delete_attachment(user_id, 'missing', 'missing') is False

    def test_resolve_attachment_file_path_blocks_traversal(self, temp_data_dir):
        assert observation_sessions._resolve_attachment_file_path('../../etc/passwd') is None
        assert observation_sessions._resolve_attachment_file_path(None) is None
        assert observation_sessions._resolve_attachment_file_path('abc.jpg') is not None

    def test_delete_session_removes_its_attachment_files(self, temp_data_dir, user_id):
        session = _create_session(user_id)
        observation_sessions.add_attachment(user_id, session['id'], 'abc.jpg', 'a.jpg', 'image/jpeg')

        file_path = os.path.join(observation_sessions.attachments_dir(), 'abc.jpg')
        observation_sessions.ensure_observation_sessions_directories()
        with open(file_path, 'wb') as file_obj:
            file_obj.write(b'fake image bytes')

        assert observation_sessions.delete_session(user_id, session['id']) is True
        assert not os.path.exists(file_path)

    def test_delete_session_tolerates_missing_attachment_file(self, temp_data_dir, user_id):
        """The metadata references a file that's already gone - deletion still succeeds."""
        session = _create_session(user_id)
        observation_sessions.add_attachment(user_id, session['id'], 'abc.jpg', 'a.jpg', 'image/jpeg')
        assert observation_sessions.delete_session(user_id, session['id']) is True

    def test_delete_session_unknown_id_returns_false(self, temp_data_dir, user_id):
        assert observation_sessions.delete_session(user_id, 'missing') is False

    def test_delete_session_skips_non_dict_attachments_in_storage(self, temp_data_dir, user_id):
        """A corrupt (non-dict) attachment entry surviving in storage is skipped rather
        than crashing the cleanup pass."""
        session = _create_session(user_id)
        data = observation_sessions.load_user_sessions(user_id)
        data['sessions'][0]['attachments'] = ['not-a-dict']
        observation_sessions.save_user_sessions(user_id, data)

        assert observation_sessions.delete_session(user_id, session['id']) is True

    def test_delete_session_logs_and_continues_when_file_removal_fails(self, temp_data_dir, user_id, monkeypatch):
        """A failure removing an attachment's file (permissions, a concurrent delete,
        ...) is logged but doesn't stop the session itself from being deleted."""
        session = _create_session(user_id)
        observation_sessions.add_attachment(user_id, session['id'], 'abc.jpg', 'a.jpg', 'image/jpeg')

        file_path = os.path.join(observation_sessions.attachments_dir(), 'abc.jpg')
        observation_sessions.ensure_observation_sessions_directories()
        with open(file_path, 'wb') as file_obj:
            file_obj.write(b'fake image bytes')

        def _fail_remove(path):
            raise OSError('cannot remove')

        monkeypatch.setattr(observation_sessions.os, 'remove', _fail_remove)
        assert observation_sessions.delete_session(user_id, session['id']) is True


class TestRenameAttachment:
    """Set/clear an attachment's custom display name (storage layer)."""

    def test_rename_sets_the_display_name(self, temp_data_dir, user_id):
        session = _create_session(user_id)
        attachment = observation_sessions.add_attachment(user_id, session['id'], 'abc.jpg', 'a.jpg', 'image/jpeg')

        renamed = observation_sessions.rename_attachment(user_id, session['id'], attachment['id'], 'My Graph')
        assert renamed['display_name'] == 'My Graph'

    def test_rename_unknown_attachment_returns_none(self, temp_data_dir, user_id):
        session = _create_session(user_id)
        assert observation_sessions.rename_attachment(user_id, session['id'], 'missing', 'x') is None

    def test_rename_unknown_session_returns_none(self, temp_data_dir, user_id):
        """The lookup loop must skip past a real, non-matching session before concluding
        the target one doesn't exist."""
        _create_session(user_id)
        assert observation_sessions.rename_attachment(user_id, 'missing', 'missing', 'x') is None

    def test_rename_returns_none_when_save_fails(self, temp_data_dir, user_id, monkeypatch):
        session = _create_session(user_id)
        attachment = observation_sessions.add_attachment(user_id, session['id'], 'abc.jpg', 'a.jpg', 'image/jpeg')
        monkeypatch.setattr(observation_sessions, 'save_user_sessions', lambda *a, **k: False)
        assert observation_sessions.rename_attachment(user_id, session['id'], attachment['id'], 'x') is None


class TestEntryCrud:
    """add/update/delete of per-target entries."""

    def test_add_entry_snapshot_fields(self, temp_data_dir, user_id):
        """The target snapshot and the actual-capture numbers are both stored."""
        session = _create_session(user_id)
        entry = observation_sessions.add_entry(
            user_id,
            session['id'],
            {
                'name': 'M31',
                'catalogue': 'Messier',
                'type': 'Galaxy',
                'constellation': 'Andromeda',
                'ra': 10.68,
                'dec': 41.27,
                'mag': 3.4,
                'size': '190x60',
                'catalogue_group_id': 'OBJ0001',
                'catalogue_aliases': {'Messier': 'M31', 'OpenNGC': 'NGC 224'},
                'alttime_file': 'obj0001',
                'frame_count': 60,
                'sub_exposure_seconds': 120,
                'integration_minutes': 120,
                'rating': 4.5,
                'notes': 'high clouds late on',
            },
        )
        assert entry['name'] == 'M31'
        assert entry['catalogue_aliases']['OpenNGC'] == 'NGC 224'
        assert entry['alttime_file'] == 'obj0001'
        assert entry['frame_count'] == 60
        assert entry['integration_minutes'] == pytest.approx(120.0)
        assert entry['rating'] == pytest.approx(4.5)
        # Astrodex links are the blueprint layer's job, never set by the storage module
        assert entry['astrodex_item_id'] is None
        assert entry['astrodex_picture_id'] is None

    def test_add_entry_requires_name(self, temp_data_dir, user_id):
        """An entry without a target name is refused."""
        session = _create_session(user_id)
        assert observation_sessions.add_entry(user_id, session['id'], {'frame_count': 5}) is None

    def test_add_entry_missing_session(self, temp_data_dir, user_id):
        """Adding to an unknown session yields None."""
        assert observation_sessions.add_entry(user_id, 'missing', {'name': 'M42'}) is None

    def test_add_entry_defaults_are_none(self, temp_data_dir, user_id):
        """Unsupplied numeric fields stay null rather than defaulting to zero."""
        session = _create_session(user_id)
        entry = observation_sessions.add_entry(user_id, session['id'], {'name': 'M42'})
        for field in ('frame_count', 'sub_exposure_seconds', 'integration_minutes', 'rating', 'planned_minutes'):
            assert entry[field] is None
        assert entry['combination_used_components'] is None
        assert entry['combination_id'] is None
        assert entry['combination_name'] is None

    def test_add_entry_stores_planned_minutes(self, temp_data_dir, user_id):
        """planned_minutes is a frozen snapshot, settable at add time like the other
        identity/provenance fields - the blueprint layer never lets a manual "Add
        target" form send it, but nothing about the storage layer forbids it (e.g. a
        future manual-import path)."""
        session = _create_session(user_id)
        entry = observation_sessions.add_entry(user_id, session['id'], {'name': 'M42', 'planned_minutes': 60})
        assert entry['planned_minutes'] == pytest.approx(60.0)

    def test_update_entry_cannot_change_planned_minutes(self, temp_data_dir, user_id):
        """Not in ENTRY_UPDATABLE_FIELDS - frozen once set, like source_plan_entry_id."""
        session = _create_session(user_id)
        entry = observation_sessions.add_entry(user_id, session['id'], {'name': 'M42', 'planned_minutes': 60})
        updated = observation_sessions.update_entry(user_id, session['id'], entry['id'], {'planned_minutes': 999})
        assert updated['planned_minutes'] == pytest.approx(60.0)

    def test_update_entry(self, temp_data_dir, user_id):
        """The actual-capture fields are updatable."""
        session = _create_session(user_id)
        entry = observation_sessions.add_entry(user_id, session['id'], {'name': 'M42'})
        updated = observation_sessions.update_entry(
            user_id,
            session['id'],
            entry['id'],
            {'frame_count': 30, 'integration_minutes': 45.5, 'rating': 3, 'notes': 'core blown out'},
        )
        assert updated['frame_count'] == 30
        assert updated['integration_minutes'] == pytest.approx(45.5)
        assert updated['rating'] == pytest.approx(3.0)
        assert updated['notes'] == 'core blown out'

    def test_update_entry_keeps_target_snapshot_frozen(self, temp_data_dir, user_id):
        """Identity fields captured at add time are not writable afterwards."""
        session = _create_session(user_id)
        entry = observation_sessions.add_entry(user_id, session['id'], {'name': 'M42', 'catalogue': 'Messier'})
        updated = observation_sessions.update_entry(
            user_id, session['id'], entry['id'], {'name': 'M43', 'catalogue': 'Other'}
        )
        assert updated['name'] == 'M42'
        assert updated['catalogue'] == 'Messier'

    def test_update_entry_accepts_used_components_override(self, temp_data_dir, user_id):
        """A per-entry equipment override is stored as-is; a non-dict becomes None."""
        session = _create_session(user_id)
        entry = observation_sessions.add_entry(user_id, session['id'], {'name': 'M42'})

        override = {'telescope': True, 'camera': True, 'filter_ids': ['f1']}
        updated = observation_sessions.update_entry(
            user_id, session['id'], entry['id'], {'combination_used_components': override}
        )
        assert updated['combination_used_components'] == override

        cleared = observation_sessions.update_entry(
            user_id, session['id'], entry['id'], {'combination_used_components': 'not a dict'}
        )
        assert cleared['combination_used_components'] is None

    def test_update_entry_combination_override(self, temp_data_dir, user_id):
        """An entry can carry its own equipment combination, independent of the
        session's own - e.g. the session defaults to one rig but this one target was
        shot with a different one - and clearing it back to null restores "same as the
        session"."""
        session = _create_session(user_id)
        entry = observation_sessions.add_entry(user_id, session['id'], {'name': 'M42'})

        overridden = observation_sessions.update_entry(
            user_id,
            session['id'],
            entry['id'],
            {'combination_id': 'combo-dob', 'combination_name': 'Dobsonian rig'},
        )
        assert overridden['combination_id'] == 'combo-dob'
        assert overridden['combination_name'] == 'Dobsonian rig'

        cleared = observation_sessions.update_entry(
            user_id, session['id'], entry['id'], {'combination_id': None, 'combination_name': None}
        )
        assert cleared['combination_id'] is None
        assert cleared['combination_name'] is None

    def test_update_entry_can_move_to_a_different_night(self, temp_data_dir, user_id):
        session = _create_session(user_id, date='2026-07-14')
        second_night = observation_sessions.add_night(user_id, session['id'], {'date': '2026-07-15'})
        entry = observation_sessions.add_entry(user_id, session['id'], {'name': 'M42'})

        updated = observation_sessions.update_entry(
            user_id, session['id'], entry['id'], {'night_id': second_night['id']}
        )
        assert updated['night_id'] == second_night['id']

    def test_update_entry_missing(self, temp_data_dir, user_id):
        """Unknown session or entry ids yield None."""
        session = _create_session(user_id)
        assert observation_sessions.update_entry(user_id, session['id'], 'missing', {'notes': 'x'}) is None
        assert observation_sessions.update_entry(user_id, 'missing', 'missing', {'notes': 'x'}) is None

    def test_delete_entry(self, temp_data_dir, user_id):
        """Deleting an entry removes it and leaves the session in place."""
        session = _create_session(user_id)
        entry = observation_sessions.add_entry(user_id, session['id'], {'name': 'M42'})

        assert observation_sessions.delete_entry(user_id, session['id'], entry['id']) is True
        assert observation_sessions.get_session(user_id, session['id'])['entries'] == []
        assert observation_sessions.delete_entry(user_id, session['id'], entry['id']) is False
        assert observation_sessions.delete_entry(user_id, 'missing', entry['id']) is False

    def test_add_entry_returns_none_when_save_fails(self, temp_data_dir, user_id, monkeypatch):
        session = _create_session(user_id)
        monkeypatch.setattr(observation_sessions, 'save_user_sessions', lambda *a, **k: False)
        assert observation_sessions.add_entry(user_id, session['id'], {'name': 'M42'}) is None

    def test_update_entry_skips_non_matching_entries(self, temp_data_dir, user_id):
        """The update loop must skip past entries that aren't the target one."""
        session = _create_session(user_id)
        first = observation_sessions.add_entry(user_id, session['id'], {'name': 'M31'})
        second = observation_sessions.add_entry(user_id, session['id'], {'name': 'M42'})
        updated = observation_sessions.update_entry(user_id, session['id'], second['id'], {'notes': 'second'})
        assert updated['id'] == second['id']
        assert updated['notes'] == 'second'
        reloaded_first = observation_sessions.get_session(user_id, session['id'])['entries'][0]
        assert reloaded_first['id'] == first['id']
        assert reloaded_first['notes'] == ''

    def test_update_entry_accepts_sub_exposure_seconds(self, temp_data_dir, user_id):
        session = _create_session(user_id)
        entry = observation_sessions.add_entry(user_id, session['id'], {'name': 'M42'})
        updated = observation_sessions.update_entry(user_id, session['id'], entry['id'], {'sub_exposure_seconds': 180})
        assert updated['sub_exposure_seconds'] == pytest.approx(180.0)

    def test_update_entry_returns_none_when_save_fails(self, temp_data_dir, user_id, monkeypatch):
        session = _create_session(user_id)
        entry = observation_sessions.add_entry(user_id, session['id'], {'name': 'M42'})
        monkeypatch.setattr(observation_sessions, 'save_user_sessions', lambda *a, **k: False)
        assert observation_sessions.update_entry(user_id, session['id'], entry['id'], {'notes': 'x'}) is None


class TestAstrodexLink:
    """link_entry_to_astrodex is a pure setter, never a synchroniser."""

    def test_many_entries_are_linked_with_one_save(self, user_id, monkeypatch):
        """Entries of several sessions get their item; the others are left as they are."""
        first = observation_sessions.create_session(user_id, 'someone', {'date': '2026-01-01'})
        second = observation_sessions.create_session(user_id, 'someone', {'date': '2026-01-02'})
        entries = [
            (session['id'], observation_sessions.add_entry(user_id, session['id'], {'name': name})['id'])
            for session, name in ((first, 'M 1'), (first, 'M 2'), (second, 'M 3'))
        ]
        saves = []
        save = observation_sessions.save_user_sessions
        monkeypatch.setattr(
            observation_sessions, 'save_user_sessions', lambda *args, **kwargs: saves.append(1) or save(*args, **kwargs)
        )
        links = {entries[0]: 'item-1', entries[2]: 'item-3', (first['id'], 'unknown'): 'item-x'}
        assert observation_sessions.link_entries_to_astrodex(user_id, links)
        assert len(saves) == 1
        stored = {
            (session['id'], entry['id']): entry['astrodex_item_id']
            for session in observation_sessions.get_user_sessions(user_id)
            for entry in session['entries']
        }
        assert stored == {entries[0]: 'item-1', entries[1]: None, entries[2]: 'item-3'}
        assert not observation_sessions.link_entries_to_astrodex(user_id, {(first['id'], 'unknown'): 'item-x'})
        assert len(saves) == 1

    def test_link_sets_item_id(self, temp_data_dir, user_id):
        """Linking stores the item id and leaves the picture id untouched."""
        session = _create_session(user_id)
        entry = observation_sessions.add_entry(user_id, session['id'], {'name': 'M31', 'frame_count': 10})

        linked = observation_sessions.link_entry_to_astrodex(user_id, session['id'], entry['id'], 'item-1')
        assert linked['astrodex_item_id'] == 'item-1'
        assert linked['astrodex_picture_id'] is None

    def test_link_is_idempotent(self, temp_data_dir, user_id):
        """Re-linking the same item id is a harmless no-op update."""
        session = _create_session(user_id)
        entry = observation_sessions.add_entry(user_id, session['id'], {'name': 'M31'})

        observation_sessions.link_entry_to_astrodex(user_id, session['id'], entry['id'], 'item-1')
        linked = observation_sessions.link_entry_to_astrodex(user_id, session['id'], entry['id'], 'item-1')
        assert linked['astrodex_item_id'] == 'item-1'

    def test_item_only_link_never_clears_an_attached_picture(self, temp_data_dir, user_id):
        """A later item-only link must not orphan an already-attached picture."""
        session = _create_session(user_id)
        entry = observation_sessions.add_entry(user_id, session['id'], {'name': 'M31'})

        observation_sessions.link_entry_to_astrodex(user_id, session['id'], entry['id'], 'item-1', 'pic-1')
        linked = observation_sessions.link_entry_to_astrodex(user_id, session['id'], entry['id'], 'item-1')
        assert linked['astrodex_picture_id'] == 'pic-1'

    def test_link_requires_item_id_and_existing_entry(self, temp_data_dir, user_id):
        """A blank item id or an unknown entry yields None."""
        session = _create_session(user_id)
        entry = observation_sessions.add_entry(user_id, session['id'], {'name': 'M31'})
        assert observation_sessions.link_entry_to_astrodex(user_id, session['id'], entry['id'], '') is None
        assert observation_sessions.link_entry_to_astrodex(user_id, session['id'], 'missing', 'item-1') is None
        assert observation_sessions.link_entry_to_astrodex(user_id, 'missing', entry['id'], 'item-1') is None

    def test_link_returns_none_when_save_fails(self, temp_data_dir, user_id, monkeypatch):
        session = _create_session(user_id)
        entry = observation_sessions.add_entry(user_id, session['id'], {'name': 'M31'})
        monkeypatch.setattr(observation_sessions, 'save_user_sessions', lambda *a, **k: False)
        assert observation_sessions.link_entry_to_astrodex(user_id, session['id'], entry['id'], 'item-1') is None


class TestAstrodexBacklinkIndex:
    """build_astrodex_session_backlink_index() - the reverse of link_entry_to_astrodex()."""

    def test_empty_sessions_yield_empty_index(self, temp_data_dir, user_id):
        matches_by_item, first_match_by_picture = observation_sessions.build_astrodex_session_backlink_index(user_id)
        assert matches_by_item == {}
        assert first_match_by_picture == {}

    def test_item_only_link_is_indexed_by_item(self, temp_data_dir, user_id):
        """An entry with only an item id (no picture yet) indexes under the item."""
        session = _create_session(user_id)
        entry = observation_sessions.add_entry(user_id, session['id'], {'name': 'M31'})
        observation_sessions.link_entry_to_astrodex(user_id, session['id'], entry['id'], 'item-1')

        matches_by_item, first_match_by_picture = observation_sessions.build_astrodex_session_backlink_index(user_id)
        assert [m['session_id'] for m in matches_by_item['item-1']] == [session['id']]
        assert matches_by_item['item-1'][0]['entry_id'] == entry['id']
        assert first_match_by_picture == {}

    def test_picture_link_is_indexed_by_both_item_and_picture(self, temp_data_dir, user_id):
        session = _create_session(user_id)
        entry = observation_sessions.add_entry(user_id, session['id'], {'name': 'M31'})
        observation_sessions.link_entry_to_astrodex(user_id, session['id'], entry['id'], 'item-1', 'pic-1')

        matches_by_item, first_match_by_picture = observation_sessions.build_astrodex_session_backlink_index(user_id)
        assert 'item-1' in matches_by_item
        assert first_match_by_picture['pic-1']['entry_id'] == entry['id']

    def test_same_item_across_two_sessions_accumulates(self, temp_data_dir, user_id):
        """An item captured on two different nights gets two matches in the item index."""
        session_a = _create_session(user_id, date='2026-07-10')
        entry_a = observation_sessions.add_entry(user_id, session_a['id'], {'name': 'M31'})
        observation_sessions.link_entry_to_astrodex(user_id, session_a['id'], entry_a['id'], 'item-1')

        session_b = _create_session(user_id, date='2026-07-14')
        entry_b = observation_sessions.add_entry(user_id, session_b['id'], {'name': 'M31'})
        observation_sessions.link_entry_to_astrodex(user_id, session_b['id'], entry_b['id'], 'item-1')

        matches_by_item, _ = observation_sessions.build_astrodex_session_backlink_index(user_id)
        assert {m['session_id'] for m in matches_by_item['item-1']} == {session_a['id'], session_b['id']}

    def test_only_scans_the_given_user(self, temp_data_dir, user_id):
        """Sessions are private - another user's link never appears in this user's index."""
        other_user = str(uuid.uuid4())
        other_session = _create_session(other_user)
        other_entry = observation_sessions.add_entry(other_user, other_session['id'], {'name': 'M31'})
        observation_sessions.link_entry_to_astrodex(other_user, other_session['id'], other_entry['id'], 'item-1')

        matches_by_item, first_match_by_picture = observation_sessions.build_astrodex_session_backlink_index(user_id)
        assert matches_by_item == {}
        assert first_match_by_picture == {}

    def test_entry_without_any_astrodex_link_is_skipped(self, temp_data_dir, user_id):
        """A plain entry that was never linked to Astrodex contributes nothing to
        either index."""
        session = _create_session(user_id)
        observation_sessions.add_entry(user_id, session['id'], {'name': 'M31'})

        matches_by_item, first_match_by_picture = observation_sessions.build_astrodex_session_backlink_index(user_id)
        assert matches_by_item == {}
        assert first_match_by_picture == {}

    def test_non_dict_entry_in_storage_is_skipped(self, temp_data_dir, user_id):
        """A corrupt (non-dict) entry surviving in storage is skipped rather than
        crashing the index build."""
        _create_session(user_id)
        data = observation_sessions.load_user_sessions(user_id)
        data['sessions'][0]['entries'] = ['not-a-dict']
        observation_sessions.save_user_sessions(user_id, data)

        matches_by_item, first_match_by_picture = observation_sessions.build_astrodex_session_backlink_index(user_id)
        assert matches_by_item == {}
        assert first_match_by_picture == {}

    def test_entry_with_only_a_picture_id_is_indexed_by_picture_only(self, temp_data_dir, user_id):
        """A picture-only link (no item id) still gets picked up by the picture index -
        defensive coverage for a shape link_entry_to_astrodex itself never produces."""
        session = _create_session(user_id)
        entry = observation_sessions.add_entry(user_id, session['id'], {'name': 'M31'})
        data = observation_sessions.load_user_sessions(user_id)
        data['sessions'][0]['entries'][0]['astrodex_picture_id'] = 'pic-only'
        observation_sessions.save_user_sessions(user_id, data)

        matches_by_item, first_match_by_picture = observation_sessions.build_astrodex_session_backlink_index(user_id)
        assert matches_by_item == {}
        assert first_match_by_picture['pic-only']['entry_id'] == entry['id']


class TestCreateSessionFromPlan:
    """Plan My Night import mapping and idempotency."""

    @staticmethod
    def _plan():
        return {
            'plan_date': '2026-08-01',
            'location_id': 'loc-1',
            'location_name': 'Backyard',
            'combination_id': 'combo-1',
            'combination_name': 'Refractor + ASI',
            'night_start': '2026-08-01T20:15:00+00:00',
            'night_end': '2026-08-02T04:45:00+00:00',
            'entries': [
                {
                    'id': 'plan-entry-1',
                    'name': 'M31',
                    'catalogue': 'Messier',
                    'type': 'Galaxy',
                    'constellation': 'Andromeda',
                    'ra': 10.68,
                    'dec': 41.27,
                    'mag': 3.4,
                    'size': '190x60',
                    'catalogue_group_id': 'OBJ0001',
                    'catalogue_aliases': {'Messier': 'M31'},
                    'alttime_file': 'obj0001',
                    'planned_minutes': 60,
                },
                {'id': 'plan-entry-2', 'name': 'M42', 'catalogue': 'Messier'},
            ],
        }

    def test_creates_session_seeded_from_plan(self, temp_data_dir, user_id):
        """Session-level location/combination come from the plan's frozen fields; date
        and the nautical-twilight window seed the session's first (only) night."""
        session = observation_sessions.create_session_from_plan(user_id, 'tester', self._plan())

        assert len(session['nights']) == 1
        night = session['nights'][0]
        assert night['date'] == '2026-08-01'
        assert session['location_id'] == 'loc-1'
        assert session['location_name'] == 'Backyard'
        assert session['combination_id'] == 'combo-1'
        assert session['imported_from_plan_combination_id'] == 'combo-1'
        # The night's nautical-twilight window comes straight from the plan.
        assert night['start_time'] == '2026-08-01T20:15:00+00:00'
        assert night['end_time'] == '2026-08-02T04:45:00+00:00'
        assert [entry['name'] for entry in session['entries']] == ['M31', 'M42']
        assert session['entries'][0]['source_plan_entry_id'] == 'plan-entry-1'
        assert session['entries'][0]['alttime_file'] == 'obj0001'
        # The plan's scheduled duration carries over as a frozen "planned" snapshot,
        # comparable later against what was actually logged; a plan entry with no
        # planned_minutes of its own (M42) imports as null, not zero.
        assert session['entries'][0]['planned_minutes'] == pytest.approx(60.0)
        assert session['entries'][1]['planned_minutes'] is None
        # Every imported entry is attributed to that first night.
        assert all(entry['night_id'] == night['id'] for entry in session['entries'])
        # Imported entries carry no capture numbers yet - that's what the user logs next
        assert session['entries'][0]['frame_count'] is None

    def test_default_plan_marker(self, temp_data_dir, user_id):
        """A plan with no combination is still traceable via the 'default' marker."""
        plan = self._plan()
        plan['combination_id'] = None
        session = observation_sessions.create_session_from_plan(user_id, 'tester', plan)
        assert session['imported_from_plan_combination_id'] == 'default'

    def test_falls_back_to_today_when_plan_has_no_date(self, temp_data_dir, user_id):
        """A plan missing plan_date still produces a dated first night."""
        plan = self._plan()
        plan.pop('plan_date')
        session = observation_sessions.create_session_from_plan(user_id, 'tester', plan)
        assert len(session['nights'][0]['date']) == 10

    def test_missing_night_window_leaves_times_unset(self, temp_data_dir, user_id):
        """A plan with no night_start/night_end still creates a session, times just stay null."""
        plan = self._plan()
        plan.pop('night_start')
        plan.pop('night_end')
        session = observation_sessions.create_session_from_plan(user_id, 'tester', plan)
        assert session['nights'][0]['start_time'] is None
        assert session['nights'][0]['end_time'] is None

    def test_merge_into_existing_session_is_idempotent(self, temp_data_dir, user_id):
        """Re-importing the same plan (same date) reuses the existing night rather than
        duplicating it, and adds nothing; a new plan target is appended once."""
        session = observation_sessions.create_session_from_plan(user_id, 'tester', self._plan())

        merged = observation_sessions.create_session_from_plan(user_id, 'tester', self._plan(), session['id'])
        assert len(merged['entries']) == 2
        assert len(merged['nights']) == 1

        plan = self._plan()
        plan['entries'].append({'id': 'plan-entry-3', 'name': 'NGC 7000', 'catalogue': 'OpenNGC'})
        merged = observation_sessions.create_session_from_plan(user_id, 'tester', plan, session['id'])
        assert [entry['name'] for entry in merged['entries']] == ['M31', 'M42', 'NGC 7000']
        assert len(merged['nights']) == 1

    def test_merge_of_a_different_date_appends_a_new_night(self, temp_data_dir, user_id):
        """Importing a second night's plan into an ongoing multi-night session appends a
        new night rather than reusing the first one - the 'day 2, add the new plan' flow."""
        session = observation_sessions.create_session_from_plan(user_id, 'tester', self._plan())

        plan_day_2 = self._plan()
        plan_day_2['plan_date'] = '2026-08-02'
        plan_day_2['night_start'] = '2026-08-02T20:15:00+00:00'
        plan_day_2['night_end'] = '2026-08-03T04:45:00+00:00'
        plan_day_2['entries'] = [{'id': 'plan-entry-9', 'name': 'M13', 'catalogue': 'Messier'}]

        merged = observation_sessions.create_session_from_plan(user_id, 'tester', plan_day_2, session['id'])
        assert [n['date'] for n in merged['nights']] == ['2026-08-01', '2026-08-02']

        new_entry = next(entry for entry in merged['entries'] if entry['name'] == 'M13')
        second_night = next(n for n in merged['nights'] if n['date'] == '2026-08-02')
        assert new_entry['night_id'] == second_night['id']

    def test_merge_into_unknown_session(self, temp_data_dir, user_id):
        """Merging into a session that doesn't exist yields None."""
        assert observation_sessions.create_session_from_plan(user_id, 'tester', self._plan(), 'missing') is None

    def test_non_dict_plan(self, temp_data_dir, user_id):
        """A malformed plan payload yields None instead of raising."""
        assert observation_sessions.create_session_from_plan(user_id, 'tester', None) is None

    def test_merge_returns_none_when_save_fails(self, temp_data_dir, user_id, monkeypatch):
        session = observation_sessions.create_session_from_plan(user_id, 'tester', self._plan())
        monkeypatch.setattr(observation_sessions, 'save_user_sessions', lambda *a, **k: False)
        result = observation_sessions.create_session_from_plan(user_id, 'tester', self._plan(), session['id'])
        assert result is None

    def test_fresh_import_returns_none_when_session_creation_fails(self, temp_data_dir, user_id, monkeypatch):
        monkeypatch.setattr(observation_sessions, 'save_user_sessions', lambda *a, **k: False)
        assert observation_sessions.create_session_from_plan(user_id, 'tester', self._plan()) is None

    def test_fresh_import_returns_none_when_final_save_fails(self, temp_data_dir, user_id, monkeypatch):
        """The initial create_session() write can succeed while the follow-up write that
        attaches the imported entries still fails."""
        calls = {'n': 0}
        original_save = observation_sessions.save_user_sessions

        def _flaky_save(*args, **kwargs):
            calls['n'] += 1
            if calls['n'] == 2:
                return False
            return original_save(*args, **kwargs)

        monkeypatch.setattr(observation_sessions, 'save_user_sessions', _flaky_save)
        assert observation_sessions.create_session_from_plan(user_id, 'tester', self._plan()) is None


class TestProjectLink:
    """The imaging project an entry counts towards (v1.10): stored, updatable, set in bulk."""

    def _session(self, user_id):
        return observation_sessions.create_session(user_id, 'tester', {'date': '2026-12-10'})

    def test_entry_keeps_the_project_it_was_added_with_and_can_change_it(self, temp_data_dir, user_id):
        session = self._session(user_id)
        entry = observation_sessions.add_entry(user_id, session['id'], {'name': 'M 42', 'project_id': 'p1'})
        assert entry['project_id'] == 'p1'
        updated = observation_sessions.update_entry(user_id, session['id'], entry['id'], {'project_id': ''})
        assert updated['project_id'] is None
        plain = observation_sessions.add_entry(user_id, session['id'], {'name': 'M 31'})
        assert plain['project_id'] is None

    def test_set_entries_project_links_and_unlinks_the_selected_entries(self, temp_data_dir, user_id):
        session = self._session(user_id)
        for name in ('M 42', 'M 42', 'M 31'):
            observation_sessions.add_entry(user_id, session['id'], {'name': name})

        linked = observation_sessions.set_entries_project(user_id, 'p1', lambda entry: entry['name'] == 'M 42')
        assert linked == 2
        # Entries already on that project are not counted again
        assert observation_sessions.set_entries_project(user_id, 'p1', lambda entry: entry['name'] == 'M 42') == 0
        names = [
            (entry['name'], entry['project_id'])
            for entry in observation_sessions.get_session(user_id, session['id'])['entries']
        ]
        assert names == [('M 42', 'p1'), ('M 42', 'p1'), ('M 31', None)]

        assert (
            observation_sessions.set_entries_project(user_id, None, lambda entry: entry.get('project_id') == 'p1') == 2
        )

    def test_set_entries_project_skips_malformed_sessions(self, user_id, monkeypatch):
        data = {'sessions': ['junk', {'id': 's1', 'entries': [{'id': 'e1', 'name': 'M 42'}]}]}
        monkeypatch.setattr(observation_sessions, 'load_user_sessions', lambda *args, **kwargs: data)
        monkeypatch.setattr(observation_sessions, 'save_user_sessions', lambda *args, **kwargs: True)
        assert observation_sessions.set_entries_project(user_id, 'p1', lambda entry: True) == 1
        assert data['sessions'][1]['entries'][0]['project_id'] == 'p1'

    def test_set_entries_project_reports_nothing_when_the_save_fails(self, temp_data_dir, user_id, monkeypatch):
        session = self._session(user_id)
        observation_sessions.add_entry(user_id, session['id'], {'name': 'M 42'})
        monkeypatch.setattr(observation_sessions, 'save_user_sessions', lambda *args, **kwargs: False)
        assert observation_sessions.set_entries_project(user_id, 'p1', lambda entry: True) == 0

    def test_plan_import_links_each_new_entry_through_the_callback(self, temp_data_dir, user_id):
        """Imported entries, new session or merge, are linked like entries added by hand."""
        plan = TestCreateSessionFromPlan._plan()

        def link(entry):
            return 'p42' if entry['name'] == 'M42' else None

        session = observation_sessions.create_session_from_plan(user_id, 'tester', plan, link_project=link)
        assert [(entry['name'], entry['project_id']) for entry in session['entries']] == [('M31', None), ('M42', 'p42')]

        plan['entries'].append({'id': 'plan-entry-3', 'name': 'M42', 'catalogue': 'Messier'})
        merged = observation_sessions.create_session_from_plan(
            user_id, 'tester', plan, session['id'], link_project=link
        )
        assert merged['entries'][-1]['project_id'] == 'p42'


class TestStats:
    """get_session_stats aggregation."""

    def test_empty_stats(self, temp_data_dir, user_id):
        """A user with no sessions reports all-zero counters and no average rating."""
        assert observation_sessions.get_session_stats(user_id) == {
            'total_sessions': 0,
            'total_entries': 0,
            'total_integration_minutes': 0,
            'average_rating': None,
        }

    def test_aggregates_across_sessions(self, temp_data_dir, user_id):
        """Integration minutes are summed and ratings averaged over every entry."""
        first = _create_session(user_id, date='2026-01-01')
        second = _create_session(user_id, date='2026-01-02')
        observation_sessions.add_entry(
            user_id, first['id'], {'name': 'M31', 'frame_count': 60, 'integration_minutes': 120, 'rating': 4}
        )
        observation_sessions.add_entry(
            user_id, first['id'], {'name': 'M42', 'frame_count': 20, 'integration_minutes': 30.5, 'rating': 5}
        )
        observation_sessions.add_entry(user_id, second['id'], {'name': 'M13'})

        stats = observation_sessions.get_session_stats(user_id)
        assert stats['total_sessions'] == 2
        assert stats['total_entries'] == 3
        assert stats['total_integration_minutes'] == pytest.approx(150.5)
        # Only the two rated entries count towards the average; the unrated one is excluded.
        assert stats['average_rating'] == pytest.approx(4.5)

    def test_stats_skip_non_dict_sessions_and_entries(self, temp_data_dir, user_id):
        """Malformed entries in a hand-edited or partially-corrupted document are skipped
        rather than raising."""
        _store(
            user_id,
            {
                'username': 'tester',
                'sessions': [
                    'not-a-session',
                    {'id': 's1', 'date': '2026-01-01', 'entries': ['not-an-entry', {'name': 'M31'}]},
                ],
            },
        )

        stats = observation_sessions.get_session_stats(user_id)
        assert stats['total_sessions'] == 1
        assert stats['total_entries'] == 1


class TestReferenceCounts:
    """Delete-guard / pre-delete scan helpers."""

    def test_count_sessions_for_combination(self, temp_data_dir, user_id):
        """The session-level combination_id is counted, across every user."""
        _create_session(user_id, combination_id='combo-1')
        _create_session(user_id, combination_id='combo-2')
        other_user = str(uuid.uuid4())
        _create_session(other_user, combination_id='combo-1')

        assert observation_sessions.count_sessions_for_combination('combo-1') == 2
        assert observation_sessions.count_sessions_for_combination('combo-2') == 1
        assert observation_sessions.count_sessions_for_combination('unknown') == 0
        assert observation_sessions.count_sessions_for_combination('') == 0

    def test_count_sessions_for_combination_via_entry_override(self, temp_data_dir, user_id):
        """A combination only referenced by an entry's per-target override (never the
        session's own combination_id) still counts - and a session matching on both its
        own field and one of its entries is only counted once."""
        session = _create_session(user_id, combination_id='combo-1')
        observation_sessions.add_entry(user_id, session['id'], {'name': 'M42', 'combination_id': 'combo-2'})

        only_via_entry = _create_session(user_id, combination_id=None)
        observation_sessions.add_entry(user_id, only_via_entry['id'], {'name': 'M13', 'combination_id': 'combo-2'})

        assert observation_sessions.count_sessions_for_combination('combo-1') == 1
        assert observation_sessions.count_sessions_for_combination('combo-2') == 2

    def test_count_sessions_for_location(self, temp_data_dir, user_id):
        """Location references are counted the same way."""
        _create_session(user_id, location_id='loc-1')
        _create_session(user_id, location_id='loc-1')
        assert observation_sessions.count_sessions_for_location('loc-1') == 2
        assert observation_sessions.count_sessions_for_location('loc-2') == 0
        assert observation_sessions.count_sessions_for_location('') == 0

    def test_count_sessions_for_combination_skips_non_dict_sessions_in_storage(self, temp_data_dir, user_id):
        """A corrupt (non-dict) session entry surviving in a user's document is skipped
        rather than crashing the scan."""
        _store(user_id, {'username': 'tester', 'sessions': [123, {'id': 'a', 'combination_id': 'combo-1'}]})

        assert observation_sessions.count_sessions_for_combination('combo-1') == 1

    def test_counts_without_any_session(self, temp_data_dir):
        """No stored session counts as zero references."""
        assert observation_sessions.count_sessions_for_combination('combo-1') == 0

    def test_scan_skips_malformed_documents(self, temp_data_dir, user_id):
        """A malformed stored value of another user is ignored rather than breaking the scan."""
        _create_session(user_id, combination_id='combo-1')
        _store(str(uuid.uuid4()), ['not', 'a', 'sessions', 'document'])

        assert observation_sessions.count_sessions_for_combination('combo-1') == 1


class _DummyI18n:
    """Every t() call in the PDF renderer falls back to its own English default via
    ``t(key) or 'default'`` - returning None here exercises exactly that path without
    needing a full translation table."""

    def t(self, key, **kwargs):
        return None


class TestPdfHelpers:
    """Direct tests for small PDF-rendering helpers."""

    def test_equipment_summary_from_the_snapshot(self):
        """The PDF states the recorded focal length and ratio, pixel size and image scale."""
        t = I18nManager('en').t
        snapshot = {
            'telescope': {'effective_focal_length_mm': 900.0, 'effective_focal_ratio': 4.5},
            'camera': {'pixel_size_um': 3.76},
            'image_scale_arcsec_per_px': 0.862,
        }
        summary = observation_sessions._pdf_equipment_summary(snapshot, t)
        assert summary == '900 mm f/4.5, 3.76 µm pixels, 0.86"/px'

    def test_equipment_summary_with_a_lens_and_without_snapshot(self):
        """A camera lens is summarised the same way; no snapshot gives an empty line."""
        t = I18nManager('en').t
        snapshot = {'telescope': None, 'lens': {'focal_length_mm': 135.0, 'focal_ratio': 2.0}, 'camera': None}
        assert observation_sessions._pdf_equipment_summary(snapshot, t) == '135 mm f/2.0'
        assert observation_sessions._pdf_equipment_summary(None, t) == ''

    def test_equipment_summary_needs_both_focal_length_and_ratio(self):
        """A focal length without its ratio is left out rather than half-written."""
        t = I18nManager('en').t
        snapshot = {'telescope': {'effective_focal_length_mm': 500.0}, 'camera': {'pixel_size_um': 3.76}}
        assert observation_sessions._pdf_equipment_summary(snapshot, t) == '3.76 µm pixels'

    def test_fmt_hm_utc_invalid_timestamp_returns_placeholder(self):
        assert observation_sessions._pdf_fmt_hm_utc('not-a-timestamp') == '--:--'

    def test_header_truncates_an_overlong_title(self):
        import matplotlib

        matplotlib.use('Agg', force=True)
        import matplotlib.pyplot as plt

        fig = plt.figure()
        ax = fig.add_axes((0, 0, 1, 1))
        try:
            observation_sessions._pdf_header(ax, 'A' * 60, 'Subtitle that pushes it over the limit')
        finally:
            plt.close(fig)

    def test_night_header_renders_all_conditions_and_returns_lower_cursor(self):
        """Smoke test: every condition field (including moon, absent pre-v1.3.1) plus
        notes render without error, and the cursor moves down."""
        import matplotlib

        matplotlib.use('Agg', force=True)
        import matplotlib.pyplot as plt

        fig = plt.figure()
        night = {
            'date': '2026-08-02',
            'start_time': '2026-08-02T20:30:00Z',
            'end_time': '2026-08-03T04:15:00Z',
            'sqm': 21.4,
            'seeing': 3,
            'transparency': 6,
            'moon_illumination_percent': 42.0,
            'notes': 'Clear all night, light breeze early on. ' * 4,
        }
        try:
            new_cursor = observation_sessions._pdf_render_night_header(fig, night, 0.9, _DummyI18n().t)
        finally:
            plt.close(fig)
        assert new_cursor < 0.9

    def test_night_header_truncates_notes_past_two_lines(self):
        """A night's own notes are wrapped to two lines, with an ellipsis once there
        would have been a third."""
        import matplotlib

        matplotlib.use('Agg', force=True)
        import matplotlib.pyplot as plt

        fig = plt.figure()
        long_note = 'Windy early on, clouds rolled in around midnight then cleared again near dawn. ' * 4
        night = {'date': '2026-08-02', 'notes': long_note}
        try:
            new_cursor = observation_sessions._pdf_render_night_header(fig, night, 0.9, _DummyI18n().t)
        finally:
            plt.close(fig)
        assert new_cursor < 0.9

    def test_night_header_handles_missing_conditions(self):
        """A night with nothing recorded yet (just a date) still renders cleanly."""
        import matplotlib

        matplotlib.use('Agg', force=True)
        import matplotlib.pyplot as plt

        fig = plt.figure()
        night = {'date': '2026-08-04'}
        try:
            new_cursor = observation_sessions._pdf_render_night_header(fig, night, 0.9, _DummyI18n().t)
        finally:
            plt.close(fig)
        assert new_cursor < 0.9


class TestGenerateSessionPdf:
    """backend/observation/observation_sessions.py's generate_session_pdf()."""

    def test_no_entries(self):
        import matplotlib

        matplotlib.use('Agg', force=True)

        session = {'id': 's1', 'nights': [{'id': 'n1', 'date': '2026-07-14'}], 'entries': []}
        result = observation_sessions.generate_session_pdf(session, {}, _DummyI18n())

        assert hasattr(result, 'getvalue')
        assert result.getvalue().startswith(b'%PDF')

    def test_session_with_equipment_snapshot(self):
        """A session with recorded equipment still renders."""
        import matplotlib

        matplotlib.use('Agg', force=True)

        session = {
            'id': 's1',
            'nights': [{'id': 'n1', 'date': '2026-07-14'}],
            'entries': [{'id': 'e1', 'name': 'M31'}],
            'equipment_snapshot': {'telescope': {'effective_focal_length_mm': 900.0, 'effective_focal_ratio': 4.5}},
        }
        result = observation_sessions.generate_session_pdf(session, {}, I18nManager('en'))
        assert result.getvalue().startswith(b'%PDF')

    def test_does_not_use_pyplot(self, monkeypatch):
        """Pages are standalone figures: pyplot's global registry is not thread-safe, and
        request threads can export sessions at the same time."""
        import matplotlib.pyplot as plt

        def forbidden(*_args, **_kwargs):
            raise AssertionError('pyplot used')

        monkeypatch.setattr(plt, 'figure', forbidden)
        monkeypatch.setattr(plt, 'close', forbidden)
        session = {'id': 's1', 'nights': [{'id': 'n1', 'date': '2026-07-14'}], 'entries': [{'id': 'e1', 'name': 'M31'}]}
        result = observation_sessions.generate_session_pdf(session, {}, _DummyI18n())
        assert result.getvalue().startswith(b'%PDF')

    def test_with_entries_and_photo(self, tmp_path):
        import matplotlib

        matplotlib.use('Agg', force=True)
        from PIL import Image

        image_path = tmp_path / 'photo.jpg'
        Image.new('RGB', (120, 80), color='blue').save(image_path)

        entries = [
            {
                'id': 'e1',
                'name': 'M31',
                'catalogue': 'Messier',
                'type': 'Galaxy',
                'constellation': 'Andromeda',
                'frame_count': 40,
                'sub_exposure_seconds': 180,
                'integration_minutes': 120,
                'rating': 4.5,
                'notes': 'Great night, low humidity, no dew on the corrector plate at all. ' * 3,
            },
            {'id': 'e2', 'name': 'M42', 'catalogue': 'Messier', 'frame_count': 10},
        ]
        session = {
            'id': 's1',
            'location_name': 'Backyard',
            'combination_name': 'Refractor',
            'notes': 'Clear skies all night.',
            'nights': [
                {
                    'id': 'n1',
                    'date': '2026-07-14',
                    'start_time': '2026-07-14T21:00:00Z',
                    'end_time': '2026-07-15T02:00:00Z',
                    'sqm': 21.2,
                    'seeing': 3,
                    'transparency': 6,
                }
            ],
            'entries': entries,
        }

        result = observation_sessions.generate_session_pdf(session, {'e1': str(image_path)}, _DummyI18n())

        assert result.getvalue().startswith(b'%PDF')
        assert len(result.getvalue()) > 2000

    def test_missing_image_falls_back_to_placeholder(self, tmp_path):
        """A photo path that no longer resolves on disk degrades gracefully."""
        import matplotlib

        matplotlib.use('Agg', force=True)

        session = {
            'id': 's1',
            'nights': [{'id': 'n1', 'date': '2026-07-14'}],
            'entries': [{'id': 'e1', 'name': 'M31'}],
        }
        result = observation_sessions.generate_session_pdf(session, {'e1': str(tmp_path / 'missing.jpg')}, _DummyI18n())

        assert result.getvalue().startswith(b'%PDF')

    def test_many_entries_paginate_to_overflow_pages(self):
        import matplotlib

        matplotlib.use('Agg', force=True)

        entries = [{'id': f'e{i}', 'name': f'Target {i}', 'frame_count': i + 1} for i in range(12)]
        session = {'id': 's1', 'nights': [{'id': 'n1', 'date': '2026-07-14'}], 'entries': entries}

        result = observation_sessions.generate_session_pdf(session, {}, _DummyI18n())

        assert result.getvalue().startswith(b'%PDF')
        assert len(result.getvalue()) > 5000

    def test_entry_notes_truncated_past_three_lines(self):
        import matplotlib

        matplotlib.use('Agg', force=True)

        long_note = 'Great night, low humidity, no dew on the corrector plate at all. ' * 6
        session = {
            'id': 's1',
            'nights': [{'id': 'n1', 'date': '2026-07-14'}],
            'entries': [{'id': 'e1', 'name': 'M31', 'notes': long_note}],
        }
        result = observation_sessions.generate_session_pdf(session, {}, _DummyI18n())
        assert result.getvalue().startswith(b'%PDF')

    def test_session_notes_truncated_past_four_lines(self):
        import matplotlib

        matplotlib.use('Agg', force=True)

        long_note = 'Clear skies all night, excellent transparency and rock-steady seeing throughout. ' * 8
        session = {
            'id': 's1',
            'notes': long_note,
            'nights': [{'id': 'n1', 'date': '2026-07-14'}],
            'entries': [{'id': 'e1', 'name': 'M31'}],
        }
        result = observation_sessions.generate_session_pdf(session, {}, _DummyI18n())
        assert result.getvalue().startswith(b'%PDF')

    def test_multi_night_session_groups_entries_by_night(self):
        """Each night gets its own date/conditions sub-header ahead of its own entries;
        the info panel switches to the shorter, location/equipment/totals-only layout."""
        import matplotlib

        matplotlib.use('Agg', force=True)

        session = {
            'id': 's1',
            'location_name': 'Dark Site',
            'nights': [
                {'id': 'n1', 'date': '2026-08-01', 'seeing': 3, 'transparency': 6},
                {'id': 'n2', 'date': '2026-08-02', 'seeing': 2, 'transparency': 7, 'notes': 'Windy early on.'},
            ],
            'entries': [
                {'id': 'e1', 'night_id': 'n1', 'name': 'M31', 'frame_count': 40},
                {'id': 'e2', 'night_id': 'n2', 'name': 'M42', 'frame_count': 20},
                # No night_id at all - falls back to the 'Other' group rather than
                # vanishing or crashing.
                {'id': 'e3', 'name': 'M13', 'frame_count': 10},
            ],
        }
        result = observation_sessions.generate_session_pdf(session, {}, _DummyI18n())

        assert result.getvalue().startswith(b'%PDF')
        assert len(result.getvalue()) > 2000

    def test_multi_night_session_paginates_across_many_nights(self):
        """Enough nights (each with an entry) to overflow a single page still produces a
        valid, longer PDF - exercises _ensure_room()'s page-break path for night headers."""
        import matplotlib

        matplotlib.use('Agg', force=True)

        nights = [{'id': f'n{i}', 'date': f'2026-08-{i + 1:02d}', 'seeing': 3} for i in range(15)]
        entries = [{'id': f'e{i}', 'night_id': f'n{i}', 'name': f'Target {i}', 'frame_count': i + 1} for i in range(15)]
        session = {'id': 's1', 'nights': nights, 'entries': entries}

        result = observation_sessions.generate_session_pdf(session, {}, _DummyI18n())

        assert result.getvalue().startswith(b'%PDF')
        assert len(result.getvalue()) > 5000


class TestGenerateSessionsPdf:
    """backend/observation/observation_sessions.py's generate_sessions_pdf() (global export)."""

    def test_no_sessions(self):
        import matplotlib

        matplotlib.use('Agg', force=True)

        result = observation_sessions.generate_sessions_pdf([], {}, _DummyI18n())

        assert result.getvalue().startswith(b'%PDF')

    def test_multiple_sessions_both_orders(self):
        import matplotlib

        matplotlib.use('Agg', force=True)

        sessions = [
            {
                'id': 's1',
                'nights': [{'id': 'n1', 'date': '2026-07-01'}],
                'entries': [{'id': 'e1', 'name': 'M31', 'rating': 4}],
            },
            {
                'id': 's2',
                'nights': [{'id': 'n2', 'date': '2026-07-15'}],
                'entries': [{'id': 'e2', 'name': 'M42', 'rating': 5}],
            },
        ]

        result_asc = observation_sessions.generate_sessions_pdf(
            sessions, {}, _DummyI18n(), from_date='2026-07-01', to_date='2026-07-31', order='asc'
        )
        assert result_asc.getvalue().startswith(b'%PDF')

        result_desc = observation_sessions.generate_sessions_pdf(sessions, {}, _DummyI18n(), order='desc')
        assert result_desc.getvalue().startswith(b'%PDF')

    def test_multi_night_session_shows_a_date_range_in_the_summary_table(self):
        """A multi-night session's summary row shows its date range, not just its first
        night - and sorts by its earliest night (_session_sort_key)."""
        import matplotlib

        matplotlib.use('Agg', force=True)

        sessions = [
            {
                'id': 's1',
                'nights': [
                    {'id': 'n1', 'date': '2026-08-01'},
                    {'id': 'n2', 'date': '2026-08-05'},
                ],
                'entries': [],
            },
        ]

        result = observation_sessions.generate_sessions_pdf(sessions, {}, _DummyI18n())
        assert result.getvalue().startswith(b'%PDF')

    def test_many_sessions_summary_pagination(self):
        """More sessions than fit on one summary page still produces a valid PDF."""
        import matplotlib

        matplotlib.use('Agg', force=True)

        sessions = [
            {'id': f's{i}', 'nights': [{'id': f'n{i}', 'date': f'2026-01-{(i % 28) + 1:02d}'}], 'entries': []}
            for i in range(35)
        ]

        result = observation_sessions.generate_sessions_pdf(sessions, {}, _DummyI18n())

        assert result.getvalue().startswith(b'%PDF')
        assert len(result.getvalue()) > 5000

    def test_multi_night_session_skips_nights_with_no_entries_in_the_targets_list(self):
        """A night that was added but never got any logged target is skipped in the
        per-night breakdown, rather than printing an empty section for it."""
        import matplotlib

        matplotlib.use('Agg', force=True)

        sessions = [
            {
                'id': 's1',
                'nights': [
                    {'id': 'n1', 'date': '2026-08-01'},
                    {'id': 'n2', 'date': '2026-08-02'},
                ],
                'entries': [{'id': 'e1', 'night_id': 'n1', 'name': 'M31', 'frame_count': 5}],
            },
        ]

        result = observation_sessions.generate_sessions_pdf(sessions, {}, _DummyI18n())
        assert result.getvalue().startswith(b'%PDF')

    def test_entry_with_planned_minutes_shows_a_planned_stat(self):
        import matplotlib

        matplotlib.use('Agg', force=True)

        sessions = [
            {
                'id': 's1',
                'nights': [{'id': 'n1', 'date': '2026-07-01'}],
                'entries': [{'id': 'e1', 'name': 'M31', 'planned_minutes': 90}],
            },
        ]

        result = observation_sessions.generate_sessions_pdf(sessions, {}, _DummyI18n())
        assert result.getvalue().startswith(b'%PDF')

    def test_entry_notes_truncated_past_two_lines_in_the_global_export(self):
        """The compact per-row card used by the global export (distinct from the
        per-session PDF's own wider notes block) truncates after two wrapped lines."""
        import matplotlib

        matplotlib.use('Agg', force=True)

        long_note = 'Great night, low humidity, no dew on the corrector plate at all. ' * 6
        sessions = [
            {
                'id': 's1',
                'nights': [{'id': 'n1', 'date': '2026-07-01'}],
                'entries': [{'id': 'e1', 'name': 'M31', 'notes': long_note}],
            },
        ]

        result = observation_sessions.generate_sessions_pdf(sessions, {}, _DummyI18n())
        assert result.getvalue().startswith(b'%PDF')


class TestImpossibleFigures:
    """Figures no night can reach are dropped: they are summed over a log, and over all members."""

    @pytest.mark.parametrize('value', ['nan', 'inf', float('inf'), 10**400, 1e300, -5])
    def test_entry_figures(self, temp_data_dir, user_id, value):
        session = _create_session(user_id)
        entry = observation_sessions.add_entry(
            user_id,
            session['id'],
            {
                'name': 'M31',
                'integration_minutes': value,
                'frame_count': value,
                'sub_exposure_seconds': value,
                'planned_minutes': value,
                'rating': value,
            },
        )
        for field in ('integration_minutes', 'frame_count', 'sub_exposure_seconds', 'planned_minutes', 'rating'):
            assert entry[field] is None, field

        updated = observation_sessions.update_entry(
            user_id, session['id'], entry['id'], {'integration_minutes': value, 'frame_count': value}
        )
        assert updated['integration_minutes'] is None
        assert updated['frame_count'] is None

    def test_target_identity_is_plain_data(self, temp_data_dir, user_id):
        """Coordinates are a number or a short text, other names a flat list of texts."""
        session = _create_session(user_id)
        entry = observation_sessions.add_entry(
            user_id,
            session['id'],
            {
                'name': 'M31',
                'ra': ['00h42m'],
                'dec': float('nan'),
                'mag': 3.4,
                'size': "190' x 60'",
                'catalogue_aliases': {'Messier': 'M 31', 'OpenNGC': ['NGC 224'], 'Odd': {'a': 1}},
                'combination_used_components': {'telescope': True, 'camera': 'yes', 'filter_ids': ['f1', 3]},
            },
        )
        assert (entry['ra'], entry['dec'], entry['mag'], entry['size']) == (None, None, 3.4, "190' x 60'")
        assert entry['catalogue_aliases'] == {'Messier': 'M 31'}
        assert entry['combination_used_components'] == {'telescope': True, 'filter_ids': ['f1']}
