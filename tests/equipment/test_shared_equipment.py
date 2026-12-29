"""
Tests for Shared Equipment feature
"""

import tempfile
import uuid
from unittest.mock import MagicMock, patch

import pytest

from db import documents
from equipment import equipment_profiles

USER_A = "user-a-uuid"
USER_B = "user-b-uuid"

USER_LIST = [
    {'user_id': USER_A, 'username': 'alice'},
    {'user_id': USER_B, 'username': 'bob'},
]


@pytest.fixture
def temp_data_dir(monkeypatch):
    with tempfile.TemporaryDirectory() as tmpdir:
        monkeypatch.setenv('DATA_DIR', tmpdir)
        yield tmpdir


def _mock_user_manager():
    mgr = MagicMock()
    mgr.list_users.return_value = USER_LIST
    mgr.display_names_by_id.return_value = {user['user_id']: user['username'] for user in USER_LIST}
    return mgr


def _create_telescope(user_id, name, is_shared=False):
    data = {
        'name': name,
        'manufacturer': 'TestCo',
        'telescope_type': 'Refractor',
        'aperture_mm': 100,
        'focal_length_mm': 500,
        'is_shared': is_shared,
    }
    return equipment_profiles.create_telescope(user_id, data)


# ============================================================
# is_shared defaults and persistence
# ============================================================


def test_is_shared_defaults_false(temp_data_dir):
    scope = _create_telescope(USER_A, 'Scope A')
    assert scope is not None
    assert scope.get('is_shared') is False


def test_set_shared_true(temp_data_dir):
    scope = _create_telescope(USER_A, 'Scope A')
    updated = equipment_profiles.update_telescope(
        USER_A,
        scope['id'],
        {
            **scope,
            'is_shared': True,
        },
    )
    assert updated is not None
    assert updated['is_shared'] is True


def test_shared_flag_persisted(temp_data_dir):
    scope = _create_telescope(USER_A, 'Scope A', is_shared=True)
    loaded = equipment_profiles.get_telescope(USER_A, scope['id'])
    assert loaded['is_shared'] is True


# ============================================================
# load_all_shared_equipment
# ============================================================


def test_load_shared_from_other_users(temp_data_dir):
    _create_telescope(USER_A, 'Scope A', is_shared=True)
    _create_telescope(USER_B, 'Scope B not shared', is_shared=False)
    _create_telescope(USER_B, 'Scope B shared', is_shared=True)

    with patch('utils.auth.user_manager', _mock_user_manager()):
        shared = equipment_profiles.load_all_shared_equipment('telescopes', USER_A)

    names = [s['name'] for s in shared]
    assert 'Scope B shared' in names
    assert 'Scope B not shared' not in names
    assert 'Scope A' not in names  # own user excluded


def test_non_shared_item_not_visible_to_others(temp_data_dir):
    _create_telescope(USER_B, 'Private Scope', is_shared=False)

    with patch('utils.auth.user_manager', _mock_user_manager()):
        shared = equipment_profiles.load_all_shared_equipment('telescopes', USER_A)

    assert shared == []


def test_shared_item_annotated_with_owner(temp_data_dir):
    _create_telescope(USER_B, 'Bob Scope', is_shared=True)

    with patch('utils.auth.user_manager', _mock_user_manager()):
        shared = equipment_profiles.load_all_shared_equipment('telescopes', USER_A)

    assert len(shared) == 1
    item = shared[0]
    assert item['owner_id'] == USER_B
    assert item['owner_username'] == 'bob'


# ============================================================
# compute_combination_share_status
# ============================================================


def _create_filter(user_id, name, is_shared=False):
    data = {
        'name': name,
        'filter_type': 'LRGB',
        'is_shared': is_shared,
    }
    return equipment_profiles.create_filter(user_id, data)


def test_combination_is_shared_all_own_true(temp_data_dir):
    scope = _create_telescope(USER_A, 'Scope', is_shared=True)
    filt = _create_filter(USER_A, 'H-Alpha', is_shared=True)

    combo = {
        'telescope_id': scope['id'],
        'camera_id': None,
        'mount_id': None,
        'filter_ids': [filt['id']],
        'accessory_ids': [],
    }

    with patch('utils.auth.user_manager', _mock_user_manager()):
        status = equipment_profiles.compute_combination_share_status(combo, USER_A)

    assert status['is_shared'] is True
    assert status['has_broken_share'] is False
    assert status['broken_items'] == []


def test_combination_not_shared_when_one_not_shared(temp_data_dir):
    scope = _create_telescope(USER_A, 'Scope', is_shared=True)
    filt = _create_filter(USER_A, 'H-Alpha', is_shared=False)

    combo = {
        'telescope_id': scope['id'],
        'camera_id': None,
        'mount_id': None,
        'filter_ids': [filt['id']],
        'accessory_ids': [],
    }

    with patch('utils.auth.user_manager', _mock_user_manager()):
        status = equipment_profiles.compute_combination_share_status(combo, USER_A)

    assert status['is_shared'] is False
    assert status['has_broken_share'] is False


def test_combination_broken_share_when_item_gone(temp_data_dir):
    scope = _create_telescope(USER_A, 'Scope', is_shared=True)
    ghost_id = 'nonexistent-filter-id'

    combo = {
        'telescope_id': scope['id'],
        'camera_id': None,
        'mount_id': None,
        'filter_ids': [ghost_id],
        'accessory_ids': [],
    }

    with patch('utils.auth.user_manager', _mock_user_manager()):
        status = equipment_profiles.compute_combination_share_status(combo, USER_A)

    assert status['is_shared'] is False
    assert status['has_broken_share'] is True
    assert ghost_id in status['broken_items']


def test_combination_using_shared_equipment_from_other_user(temp_data_dir):
    scope_b = _create_telescope(USER_B, 'Bob Scope', is_shared=True)

    combo = {
        'telescope_id': scope_b['id'],
        'camera_id': None,
        'mount_id': None,
        'filter_ids': [],
        'accessory_ids': [],
    }

    with patch('utils.auth.user_manager', _mock_user_manager()):
        status = equipment_profiles.compute_combination_share_status(combo, USER_A)

    assert status['is_shared'] is True
    assert status['has_broken_share'] is False


# ============================================================
# Cross-user scenario
# ============================================================


def test_shared_is_shared_field_for_filters(temp_data_dir):
    filt = _create_filter(USER_A, 'OIII', is_shared=True)
    assert filt is not None
    assert filt['is_shared'] is True


def test_update_shared_to_false(temp_data_dir):
    scope = _create_telescope(USER_A, 'Scope', is_shared=True)
    updated = equipment_profiles.update_telescope(USER_A, scope['id'], {**scope, 'is_shared': False})
    assert updated['is_shared'] is False


# ============================================================
# Cross-user delete-guard and validity status (feature.md rules)
# ============================================================


def test_shared_telescope_delete_blocked_by_other_users_combination(temp_data_dir):
    """USER_B's shared telescope, referenced by USER_A's own combination, can't be deleted by USER_B,
    who learns how many combinations use it but not what USER_A calls them."""
    scope_b = _create_telescope(USER_B, 'Bob Scope', is_shared=True)
    equipment_profiles.create_combination(
        USER_A,
        {
            'name': "Alice's Combo",
            'telescope_id': scope_b['id'],
        },
    )

    success, blocked_by = equipment_profiles.delete_telescope(USER_B, scope_b['id'])
    assert success is False
    assert blocked_by == ([], 1)


def test_validity_status_from_owner_perspective_when_shared_item_disabled(temp_data_dir):
    """USER_A's combination references USER_B's shared telescope; disabling it (by USER_B) makes
    USER_A's combination invalid when computed from USER_A's perspective."""
    scope_b = _create_telescope(USER_B, 'Bob Scope', is_shared=True)
    combo = equipment_profiles.create_combination(
        USER_A,
        {
            'name': "Alice's Combo",
            'telescope_id': scope_b['id'],
        },
    )

    with patch('utils.auth.user_manager', _mock_user_manager()):
        status = equipment_profiles.compute_combination_validity_status(combo, USER_A)
    assert status['is_valid'] is True

    equipment_profiles.update_telescope(USER_B, scope_b['id'], {**scope_b, 'is_disabled': True})

    with patch('utils.auth.user_manager', _mock_user_manager()):
        status = equipment_profiles.compute_combination_validity_status(combo, USER_A)
    assert status['is_valid'] is False
    assert scope_b['id'] in status['disabled_component_ids']


def test_load_all_shared_combinations_attaches_validity_status(temp_data_dir):
    """load_all_shared_combinations includes is_valid alongside is_shared for each entry."""
    scope_b = _create_telescope(USER_B, 'Bob Scope', is_shared=True)
    equipment_profiles.create_combination(
        USER_B,
        {
            'name': 'Shared Combo',
            'telescope_id': scope_b['id'],
        },
    )

    with patch('utils.auth.user_manager', _mock_user_manager()):
        shared = equipment_profiles.load_all_shared_combinations(exclude_user_id=USER_A)

    assert len(shared) == 1
    assert shared[0]['name'] == 'Shared Combo'
    assert shared[0]['is_valid'] is True
    assert shared[0]['owner_username'] == 'bob'


# ============================================================
# Stored values of the wrong type
# ============================================================


def _store(user_id, equipment_type, items):
    """Write stored equipment directly, bypassing the checks made on save."""
    documents.put_document(user_id, equipment_profiles.equipment_kind(equipment_type), {'items': items})


ODD_TELESCOPE = {
    'id': 'odd',
    'name': {'text': 'Odd'},
    'manufacturer': ['x'],
    'telescope_type': 7,
    'aperture_mm': 'wide',
    'focal_length_mm': float('inf'),
    'effective_focal_length': [1],
    'is_shared': True,
}


def test_a_shared_item_of_another_type_does_not_break_the_shared_list(temp_data_dir):
    """Every field takes the type of its model, so one member's item can be listed next to the others."""
    _store(USER_A, 'telescopes', [ODD_TELESCOPE, {'id': 'fine', 'name': 'Scope A', 'is_shared': True}])

    with patch('utils.auth.user_manager', _mock_user_manager()):
        shared = equipment_profiles.load_all_shared_equipment('telescopes', USER_B)

    odd, fine = shared
    assert fine['name'] == 'Scope A'
    assert (odd['name'], odd['manufacturer'], odd['telescope_type']) == ('', '', '7')
    assert (odd['aperture_mm'], odd['focal_length_mm'], odd['effective_focal_length']) == (0.0, 0.0, 0.0)


def test_a_row_that_cannot_be_read_is_skipped(temp_data_dir, monkeypatch):
    rows = [(USER_A, None), (USER_A, {'id': 'fine', 'name': 'Scope A', 'is_shared': True})]
    monkeypatch.setattr(equipment_profiles.queries, 'shared_equipment', lambda *_args: rows)
    with patch('utils.auth.user_manager', _mock_user_manager()):
        shared = equipment_profiles.load_all_shared_equipment('telescopes', USER_B)
    assert [item['name'] for item in shared] == ['Scope A']


def test_the_owner_still_sees_and_can_fix_an_odd_item(temp_data_dir):
    _store(USER_A, 'telescopes', [ODD_TELESCOPE, 'not an item'])

    items = equipment_profiles.load_user_telescopes(USER_A)['items']
    assert [item['id'] for item in items] == ['odd']

    fixed = equipment_profiles.update_telescope(
        USER_A,
        'odd',
        {'name': 'Fixed', 'telescope_type': 'Refractor', 'aperture_mm': 80, 'focal_length_mm': 480},
    )
    assert (fixed['name'], fixed['focal_length_mm']) == ('Fixed', 480.0)


def test_odd_combinations_of_one_member_leave_the_others_available(temp_data_dir):
    """Combinations of all members are scanned together: ids that are no ids are ignored."""
    scope = _create_telescope(USER_B, 'Bob Scope', is_shared=True)
    _store(
        USER_A,
        'combinations',
        [{'id': 'c-odd', 'name': 'Odd', 'telescope_id': scope['id'], 'filter_ids': 5, 'accessory_ids': [{'a': 1}]}],
    )
    equipment_profiles.create_combination(USER_B, {'name': 'Bob Combo', 'telescope_id': scope['id']})

    with patch('utils.auth.user_manager', _mock_user_manager()):
        shared = equipment_profiles.load_all_shared_combinations(exclude_user_id='someone-else')
        success, blocked_by = equipment_profiles.delete_telescope(USER_B, scope['id'])

    assert 'Bob Combo' in [combo['name'] for combo in shared]
    assert success is False
    assert blocked_by == (['Bob Combo'], 1)


def test_a_combination_that_cannot_be_evaluated_is_left_out(temp_data_dir, monkeypatch):
    scope = _create_telescope(USER_B, 'Bob Scope', is_shared=True)
    for name in ('Broken', 'Fine'):
        equipment_profiles.create_combination(USER_B, {'name': name, 'telescope_id': scope['id']})
    original = equipment_profiles.compute_combination_share_status

    def fail_on_one(combo, owner_id):
        if combo['name'] == 'Broken':
            raise RuntimeError('unreadable')
        return original(combo, owner_id)

    monkeypatch.setattr(equipment_profiles, 'compute_combination_share_status', fail_on_one)
    with patch('utils.auth.user_manager', _mock_user_manager()):
        shared = equipment_profiles.load_all_shared_combinations(exclude_user_id=USER_A)
    assert [combo['name'] for combo in shared] == ['Fine']


# ============================================================
# What stays with the owner
# ============================================================


def _create_combination(user_id, name, **components):
    return equipment_profiles.create_combination(user_id, {'name': name, **components})


def _stop_sharing(user_id, scope):
    equipment_profiles.update_telescope(user_id, scope['id'], {**scope, 'is_shared': False})


def test_notes_are_not_shown_to_the_other_members(temp_data_dir):
    scope = _create_telescope(USER_A, 'Scope', is_shared=True)
    equipment_profiles.update_telescope(USER_A, scope['id'], {**scope, 'notes': 'bought from a neighbour'})
    _create_combination(USER_A, 'Rig', telescope_id=scope['id'], notes='left in the shed')

    with patch('utils.auth.user_manager', _mock_user_manager()):
        shared = [
            *equipment_profiles.load_all_shared_equipment('telescopes', USER_B),
            *equipment_profiles.load_all_shared_combinations(USER_B),
        ]
    assert [item['name'] for item in shared] == ['Scope', 'Rig']
    assert all('notes' not in item for item in shared)
    assert equipment_profiles.get_telescope(USER_A, scope['id'])['notes'] == 'bought from a neighbour'
    assert equipment_profiles.load_user_combinations(USER_A)['items'][0]['notes'] == 'left in the shed'


@pytest.mark.parametrize('is_shared', [True, False])
def test_only_the_owner_can_delete_an_item(temp_data_dir, is_shared):
    """Somebody else's item does not exist for the caller, used by a combination or not."""
    scope = _create_telescope(USER_A, 'Scope', is_shared=is_shared)
    rig = _create_combination(USER_A, 'Rig', telescope_id=scope['id'])

    with pytest.raises(equipment_profiles.EquipmentNotFoundError):
        equipment_profiles.delete_telescope(USER_B, scope['id'])
    with pytest.raises(equipment_profiles.EquipmentNotFoundError):
        equipment_profiles.delete_combination(USER_B, rig['id'])
    assert equipment_profiles.get_combination(USER_A, rig['id'])


def test_the_owner_takes_an_item_back_by_no_longer_sharing_it(temp_data_dir):
    """The combinations of other members block a deletion only while the item is shared."""
    scope = _create_telescope(USER_A, 'Scope', is_shared=True)
    borrowed = _create_combination(USER_B, "Bob's rig", telescope_id=scope['id'])
    assert equipment_profiles.delete_telescope(USER_A, scope['id']) == (False, ([], 1))

    _stop_sharing(USER_A, scope)

    assert equipment_profiles.delete_telescope(USER_A, scope['id']) == (True, None)
    assert equipment_profiles.get_combination(USER_B, borrowed['id'])


@pytest.mark.parametrize(
    ('counter', 'reason'),
    [
        ('observation.astrodex.count_pictures_for_combination', 'in_use_by_picture'),
        ('observation.plan_my_night.count_plans_for_combination', 'in_use_by_plan'),
        ('observation.observation_sessions.count_sessions_for_combination', 'in_use_by_session'),
    ],
)
def test_the_owner_takes_a_combination_back_by_no_longer_sharing_it(temp_data_dir, monkeypatch, counter, reason):
    """What other members recorded with a combination blocks its deletion only while it is shared."""
    scope = _create_telescope(USER_A, 'Scope', is_shared=True)
    rig = _create_combination(USER_A, 'Rig', telescope_id=scope['id'])
    monkeypatch.setattr(counter, lambda _combination_id, user_id: 0 if user_id == USER_A else 1)
    assert equipment_profiles.delete_combination(USER_A, rig['id']) == (False, reason)

    _stop_sharing(USER_A, scope)

    assert equipment_profiles.delete_combination(USER_A, rig['id']) == (True, None)


def test_records_are_counted_for_one_member_or_for_all(temp_data_dir):
    """The three counters behind the deletion of a combination."""
    from observation import astrodex, observation_sessions, plan_my_night

    first, second = str(uuid.uuid4()), str(uuid.uuid4())
    for user_id in (first, second):
        item = astrodex.create_astrodex_item(user_id, {'name': 'M31', 'type': 'Galaxy'})
        astrodex.add_picture_to_item(user_id, item['id'], {'filename': f'{user_id}.jpg', 'combination_id': 'rig'})
        observation_sessions.create_session(user_id, user_id, {'date': '2026-11-20', 'combination_id': 'rig'})
        plan = {'plan_date': '2026-11-20', 'entries': [], 'combination_id': 'rig'}
        plan_my_night.save_user_plan(user_id, {'user_id': user_id, 'plan': plan}, combination_id='rig')

    for count in (
        astrodex.count_pictures_for_combination,
        observation_sessions.count_sessions_for_combination,
        plan_my_night.count_plans_for_combination,
    ):
        assert (count('rig'), count('rig', first), count('rig', 'nobody')) == (2, 1, 0)


# ============================================================
# What a combination can be made of
# ============================================================


def test_a_combination_takes_equipment_shared_with_its_owner(temp_data_dir):
    scope = _create_telescope(USER_A, 'Scope', is_shared=True)
    filt = _create_filter(USER_B, 'OIII')
    assert _create_combination(USER_B, 'Rig', telescope_id=scope['id'], filter_ids=[filt['id']])


@pytest.mark.parametrize('field', ['camera_id', 'guide_camera_id', 'mount_id', 'filter_ids', 'accessory_ids'])
def test_a_combination_refuses_equipment_of_another_type_or_member(temp_data_dir, field):
    """Every component counts: a private item, one of another type, and one that does not exist."""
    own = _create_telescope(USER_B, 'Own scope')
    private = _create_telescope(USER_A, 'Private scope')
    for other_id in (private['id'], own['id'], 'no-such-id'):
        component = [other_id] if field.endswith('_ids') else other_id
        with pytest.raises(equipment_profiles.UnavailableEquipmentError):
            _create_combination(USER_B, 'Rig', **{'telescope_id': own['id'], field: component})
    with pytest.raises(equipment_profiles.UnavailableEquipmentError):
        _create_combination(USER_B, 'Rig', telescope_id=private['id'])
    assert equipment_profiles.load_user_combinations(USER_B)['items'] == []


def test_a_combination_keeps_a_component_that_is_no_longer_shared(temp_data_dir):
    """It can still be renamed; dropping the component is final, and no other one can come in."""
    lent, own = _create_telescope(USER_A, 'Lent', is_shared=True), _create_telescope(USER_B, 'Own')
    private = _create_telescope(USER_A, 'Private')
    rig = _create_combination(USER_B, 'Rig', telescope_id=lent['id'])
    _stop_sharing(USER_A, lent)

    renamed = equipment_profiles.update_combination(USER_B, rig['id'], {**rig, 'name': 'Old rig'})
    assert (renamed['name'], renamed['telescope_id']) == ('Old rig', lent['id'])
    with pytest.raises(equipment_profiles.UnavailableEquipmentError):
        equipment_profiles.update_combination(USER_B, rig['id'], {**rig, 'telescope_id': private['id']})
    assert equipment_profiles.update_combination(USER_B, rig['id'], {**rig, 'telescope_id': own['id']})
    with pytest.raises(equipment_profiles.UnavailableEquipmentError):
        equipment_profiles.update_combination(USER_B, rig['id'], {**rig, 'telescope_id': lent['id']})


def test_a_member_finds_their_own_and_the_shared_combinations(temp_data_dir):
    shared, private = _create_telescope(USER_A, 'Shared', is_shared=True), _create_telescope(USER_A, 'Private')
    open_rig = _create_combination(USER_A, 'Open rig', telescope_id=shared['id'])
    closed_rig = _create_combination(USER_A, 'Closed rig', telescope_id=private['id'])

    def found(user_id, combination_id):
        return (equipment_profiles.find_accessible_combination(user_id, combination_id) or {}).get('name')

    assert (found(USER_A, open_rig['id']), found(USER_A, closed_rig['id'])) == ('Open rig', 'Closed rig')
    assert (found(USER_B, open_rig['id']), found(USER_B, closed_rig['id'])) == ('Open rig', None)
    assert (found(USER_B, None), found(USER_B, 'no-such-id')) == (None, None)
