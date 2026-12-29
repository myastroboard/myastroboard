"""MyAstroDisplay screens: pairing codes, device records, token lookup (connectors/myastrodisplay_devices.py)."""

import sys
import threading
import uuid
from datetime import UTC, datetime, timedelta

import pytest

from connectors import myastrodisplay_devices as devices
from db import documents, settings_store


@pytest.fixture(autouse=True)
def clean_pairings():
    settings_store.put_setting(devices.PAIRINGS_SETTING, {})
    yield
    settings_store.put_setting(devices.PAIRINGS_SETTING, {})


@pytest.fixture
def user():
    from utils.auth import user_manager

    created = user_manager.create_user(f'display_{uuid.uuid4().hex[:8]}', 'password123', 'user')
    yield created
    user_manager.delete_user(created.user_id)


def _poll(started, max_devices=3, now=None):
    return devices.poll_pairing(started['pairing_secret'], max_devices, now=now)


def _pair(user_id, name='Desk', max_devices=3):
    """Run the whole pairing; return the poll result of the screen."""
    started = devices.start_pairing('0.1.0', 'ws-s3-lcd-1.54')
    devices.confirm_pairing(user_id, '', started['code'], name, max_devices)
    return _poll(started)


class TestNormalizeCode:
    @pytest.mark.parametrize('typed, expected', [('123456', '123456'), ('123 456', '123456'), ('123-456', '123456')])
    def test_spaces_and_dashes_are_ignored(self, typed, expected):
        """A code typed the way it is displayed (grouped) is accepted."""
        assert devices.normalize_code(typed) == expected

    @pytest.mark.parametrize('typed', ['12345', '1234567', 'abcdef', None, 123456])
    def test_anything_else_is_refused(self, typed):
        """Only six digits make a code."""
        assert devices.normalize_code(typed) is None


class TestPairing:
    def test_start_returns_a_six_digit_code_and_a_secret(self):
        """The screen gets the code it displays and a secret it keeps to itself."""
        started = devices.start_pairing()
        assert len(started['code']) == 6 and started['code'].isdigit()
        assert len(started['pairing_secret']) >= 32
        assert started['expires_in'] == devices.PAIRING_TTL_S

    def test_the_secret_is_not_stored_in_clear(self):
        """Only the hash of the pairing secret is kept."""
        started = devices.start_pairing()
        stored = settings_store.get_setting(devices.PAIRINGS_SETTING)
        assert started['pairing_secret'] not in str(stored)

    def test_poll_is_pending_until_the_code_is_claimed(self):
        """Nothing is handed out before a user claims the code."""
        started = devices.start_pairing()
        assert _poll(started) == {'status': 'pending'}

    def test_full_pairing_hands_the_token_over_once(self, user):
        """After the claim, the first poll gets the token; the next one finds the pairing gone."""
        started = devices.start_pairing('0.1.0', 'board')
        devices.confirm_pairing(user.user_id, '', started['code'], 'Office', 3)

        first = _poll(started)
        assert first['status'] == 'paired'
        assert first['token'].startswith(devices.TOKEN_PREFIX)
        assert first['device']['name'] == 'Office'
        assert first['device']['firmware'] == '0.1.0'
        assert 'token_hash' not in first['device']
        assert _poll(started) == {'status': 'expired'}

    def test_the_token_is_only_stored_as_a_hash(self, user):
        """The device record holds the SHA-256 of the token, never the token."""
        result = _pair(user.user_id)
        stored = documents.get_document(user.user_id, devices.DOCUMENT_KIND)
        assert result['token'] not in str(stored)
        assert stored['devices'][0]['token_hash'] == devices._hash(result['token'])

    def test_an_unknown_code_is_refused(self, user):
        """A code nobody displays cannot be claimed."""
        started = devices.start_pairing()
        wrong = '000000' if started['code'] != '000000' else '111111'
        with pytest.raises(devices.PairingError) as err:
            devices.confirm_pairing(user.user_id, '', wrong, 'x', 3)
        assert err.value.code == 'invalid_code'

    def test_a_code_cannot_be_claimed_twice(self, user):
        """The second claim of the same code fails: the first user keeps it."""
        started = devices.start_pairing()
        devices.confirm_pairing(user.user_id, '', started['code'], 'a', 3)
        with pytest.raises(devices.PairingError) as err:
            devices.confirm_pairing(user.user_id, '', started['code'], 'b', 3)
        assert err.value.code == 'invalid_code'

    def test_an_expired_code_is_refused(self, user):
        """Past ten minutes the code is dead, on both sides."""
        started = devices.start_pairing(now=1000.0)
        later = 1000.0 + devices.PAIRING_TTL_S + 1
        with pytest.raises(devices.PairingError):
            devices.confirm_pairing(user.user_id, '', started['code'], 'x', 3, now=later)
        assert _poll(started, now=later) == {'status': 'expired'}

    def test_the_user_cap_is_enforced(self, user):
        """A user at the admin's cap cannot claim another code."""
        _pair(user.user_id, max_devices=1)
        started = devices.start_pairing()
        with pytest.raises(devices.PairingError) as err:
            devices.confirm_pairing(user.user_id, '', started['code'], 'x', 1)
        assert err.value.code == 'too_many_devices'

    def test_a_claimed_code_counts_as_a_screen(self, user):
        """Codes claimed before their screens collect the token do not add up past the cap."""
        _pair(user.user_id, max_devices=2)
        first, second = devices.start_pairing(), devices.start_pairing()
        devices.confirm_pairing(user.user_id, '', first['code'], 'a', 2)
        with pytest.raises(devices.PairingError) as err:
            devices.confirm_pairing(user.user_id, '', second['code'], 'b', 2)
        assert err.value.code == 'too_many_devices'
        assert _poll(first, max_devices=2)['status'] == 'paired'
        assert _poll(second, max_devices=2) == {'status': 'pending'}

    def test_a_claim_from_an_ended_session_does_not_count(self, user):
        """Its screen will get nothing: it must not take the place of another one."""
        ended, current = devices.start_pairing(), devices.start_pairing()
        devices.confirm_pairing(user.user_id, 'ended-session', ended['code'], 'a', 1)
        devices.confirm_pairing(user.user_id, '', current['code'], 'b', 1)
        assert _poll(current, max_devices=1)['status'] == 'paired'
        assert _poll(ended, max_devices=1) == {'status': 'expired'}

    def test_a_cap_lowered_since_the_claim_is_enforced(self, user):
        """The cap that counts is the one in force when the screen collects its token."""
        _pair(user.user_id)
        started = devices.start_pairing()
        devices.confirm_pairing(user.user_id, '', started['code'], 'x', 2)
        assert _poll(started, max_devices=1) == {'status': 'expired'}
        assert _poll(started, max_devices=5) == {'status': 'expired'}
        assert len(devices.list_devices(user.user_id)) == 1

    def test_concurrent_claims_stay_within_the_cap(self, user):
        """Several codes claimed at once by the same user: no more than the cap gets through."""
        opened = [devices.start_pairing(network=f'10.0.0.{n}') for n in range(6)]
        barrier = threading.Barrier(6)
        refused = []

        def _claim(started):
            barrier.wait()
            try:
                devices.confirm_pairing(user.user_id, '', started['code'], 'x', 2)
            except devices.PairingError as exc:
                refused.append(exc.code)

        previous = sys.getswitchinterval()
        sys.setswitchinterval(1e-6)
        try:
            threads = [threading.Thread(target=_claim, args=(started,)) for started in opened]
            for t in threads:
                t.start()
            for t in threads:
                t.join()
        finally:
            sys.setswitchinterval(previous)
        assert refused == ['too_many_devices'] * 4
        assert [_poll(started, max_devices=2)['status'] for started in opened].count('paired') == 2

    def test_a_network_replaces_its_own_oldest_code(self):
        """A screen restarted again and again, or a flood, never takes the places of the other networks."""
        other = devices.start_pairing(network='192.0.2.1', now=1000.0)
        opened = [
            devices.start_pairing(network='198.51.100.7', now=1001.0 + n)
            for n in range(devices.MAX_PENDING_PAIRINGS + 1)
        ]
        assert len(settings_store.get_setting(devices.PAIRINGS_SETTING)) == devices.MAX_PENDING_PER_NETWORK + 1
        alive = [_poll(started, now=1100.0)['status'] == 'pending' for started in opened]
        assert (
            alive
            == [False] * (len(opened) - devices.MAX_PENDING_PER_NETWORK) + [True] * devices.MAX_PENDING_PER_NETWORK
        )
        assert _poll(other, now=1100.0) == {'status': 'pending'}

    def test_a_claimed_code_is_never_replaced(self, user):
        """Its user is waiting for the screen to collect the token."""
        claimed = devices.start_pairing(network='198.51.100.7')
        devices.confirm_pairing(user.user_id, '', claimed['code'], 'Desk', 3)
        for _ in range(devices.MAX_PENDING_PER_NETWORK + 3):
            devices.start_pairing(network='198.51.100.7')
        assert _poll(claimed)['status'] == 'paired'

    def test_a_full_store_makes_room_at_the_expense_of_whoever_has_the_most(self):
        """The store does not grow, and a network with one code keeps it while another has several."""
        alone = devices.start_pairing(network='192.0.2.1', now=1000.0)
        greedy = [devices.start_pairing(network='198.51.100.7', now=1001.0 + n) for n in range(4)]
        for n in range(devices.MAX_PENDING_PAIRINGS - 5):
            devices.start_pairing(network=f'203.0.113.{n}', now=1010.0)
        started = devices.start_pairing(network='192.0.2.2', now=1020.0)

        assert len(settings_store.get_setting(devices.PAIRINGS_SETTING)) == devices.MAX_PENDING_PAIRINGS
        assert _poll(started, now=1021.0) == {'status': 'pending'} == _poll(alone, now=1021.0)
        assert [_poll(one, now=1021.0)['status'] for one in greedy] == ['expired', 'pending', 'pending', 'pending']

    def test_busy_when_every_pending_pairing_is_claimed(self):
        """Nothing can be dropped: each one has a user waiting for it."""
        for n in range(devices.MAX_PENDING_PAIRINGS):
            devices.start_pairing(network=f'203.0.113.{n}')
        pairings = settings_store.get_setting(devices.PAIRINGS_SETTING)
        settings_store.put_setting(
            devices.PAIRINGS_SETTING, {key: {**value, 'claimed_by': 'someone'} for key, value in pairings.items()}
        )
        with pytest.raises(devices.PairingError) as err:
            devices.start_pairing(network='192.0.2.1')
        assert err.value.code == 'busy'

    def test_the_address_of_the_screen_is_not_stored(self):
        """Only a digest, to tell the codes of one network from the others."""
        devices.start_pairing(network='192.0.2.1')
        assert '192.0.2.1' not in str(settings_store.get_setting(devices.PAIRINGS_SETTING))

    def test_a_corrupt_pairings_setting_counts_as_none(self):
        """A pairings setting that is not an object is read as no pending pairing."""
        settings_store.put_setting(devices.PAIRINGS_SETTING, ['junk'])
        started = devices.start_pairing()
        assert _poll(started) == {'status': 'pending'}

    def test_a_code_already_pending_is_drawn_again(self, monkeypatch):
        """Two pending pairings never share a code: a drawn code already in use is redrawn."""
        draws = iter([111111, 111111, 222222])
        monkeypatch.setattr(devices.secrets, 'randbelow', lambda _bound: next(draws))
        assert devices.start_pairing()['code'] == '111111'
        assert devices.start_pairing()['code'] == '222222'

    def test_a_device_that_cannot_be_stored_expires_the_pairing(self, user, monkeypatch):
        """When the claiming account vanished before the poll, the screen is told the pairing expired."""
        started = devices.start_pairing()
        devices.confirm_pairing(user.user_id, '', started['code'], 'Desk', 3)

        def refuse(*_args, **_kwargs):
            raise RuntimeError('FOREIGN KEY constraint failed')

        monkeypatch.setattr(devices.documents, 'put_document', refuse)
        assert _poll(started) == {'status': 'expired'}
        monkeypatch.undo()
        assert devices.list_devices(user.user_id) == []

    def test_a_bogus_secret_finds_nothing(self):
        """A poll without the right secret never learns anything."""
        devices.start_pairing()
        assert devices.poll_pairing('not-the-secret', 3) == {'status': 'expired'}
        assert devices.poll_pairing(None, 3) == {'status': 'expired'}

    def test_concurrent_polls_hand_the_token_out_once(self, user):
        """Several polls racing on a claimed pairing: exactly one gets the token, one device exists."""
        started = devices.start_pairing()
        devices.confirm_pairing(user.user_id, '', started['code'], 'Race', 3)
        barrier = threading.Barrier(6)
        results = []

        def _race():
            barrier.wait()
            results.append(_poll(started))

        previous = sys.getswitchinterval()
        sys.setswitchinterval(1e-6)
        try:
            threads = [threading.Thread(target=_race) for _ in range(6)]
            for t in threads:
                t.start()
            for t in threads:
                t.join()
        finally:
            sys.setswitchinterval(previous)

        assert sum(1 for r in results if r['status'] == 'paired') == 1
        assert len(devices.list_devices(user.user_id)) == 1


class TestAuthenticate:
    def test_a_paired_token_finds_its_device(self, user):
        """The token identifies the user and the device."""
        result = _pair(user.user_id)
        found = devices.authenticate(result['token'])
        assert found is not None
        assert found[0] == user.user_id
        assert found[1]['id'] == result['device']['id']

    @pytest.mark.parametrize('token', [None, '', 'Bearer x', 'mad_unknown'])
    def test_anything_else_is_rejected(self, token):
        """No token, a malformed one or an unknown one is refused."""
        assert devices.authenticate(token) is None

    def test_revoking_stops_the_token_at_once(self, user):
        """A revoked screen is refused on its very next request."""
        result = _pair(user.user_id)
        assert devices.authenticate(result['token']) is not None
        assert devices.revoke_device(user.user_id, result['device']['id']) is True
        assert devices.authenticate(result['token']) is None

    def test_revoking_an_unknown_device_says_so(self, user):
        """Revoking nothing returns False."""
        assert devices.revoke_device(user.user_id, 'nope') is False

    def test_each_screen_of_a_user_is_found_by_its_own_token(self, user):
        """With several screens, each token finds its own device, not the first one listed."""
        first = _pair(user.user_id, name='Desk')
        second = _pair(user.user_id, name='Office')
        assert devices.authenticate(second['token'])[1]['id'] == second['device']['id']
        assert devices.authenticate(first['token'])[1]['id'] == first['device']['id']


class TestUpdate:
    def test_rename_and_location(self, user):
        """A device can be renamed and pointed at a fixed location."""
        result = _pair(user.user_id)
        updated = devices.update_device(
            user.user_id, result['device']['id'], name='  Living   room ', location=('fixed', ['a'])
        )
        assert updated['name'] == 'Living room'
        assert updated['location_mode'] == 'fixed'
        assert updated['location_ids'] == ['a']

    def test_unknown_device_is_none(self, user):
        """Updating a device that does not exist changes nothing."""
        assert devices.update_device(user.user_id, 'nope', name='x') is None

    def test_updating_the_second_device_leaves_the_first_alone(self, user):
        """Only the device with the given id changes."""
        first = _pair(user.user_id, name='Desk')
        second = _pair(user.user_id, name='Office')
        devices.update_device(user.user_id, second['device']['id'], name='Garden')
        names = {d['id']: d['name'] for d in devices.list_devices(user.user_id)}
        assert names == {first['device']['id']: 'Desk', second['device']['id']: 'Garden'}

    def test_an_update_that_changes_nothing_writes_nothing(self, user):
        """Saving the same values returns the device without a database write."""
        result = _pair(user.user_id, name='Desk')
        revision = documents_revision()
        updated = devices.update_device(user.user_id, result['device']['id'], name='Desk')
        assert updated['name'] == 'Desk'
        assert documents_revision() == revision

    @pytest.mark.parametrize(
        'mode, ids, expected',
        [
            ('default', None, ('default', [])),
            ('fixed', ['a'], ('fixed', ['a'])),
            ('rotation', ['a', 'b'], ('rotation', ['a', 'b'])),
            ('rotation', ['a', 'a', 'b'], ('rotation', ['a', 'b'])),
            ('fixed', ['a', 'b'], None),
            ('fixed', ['z'], None),
            ('rotation', ['a'], None),
            ('rotation', ['a', 'b', 'c', 'd', 'e'], None),
            ('everywhere', [], None),
            ('fixed', 'a', None),
        ],
    )
    def test_location_choice_validation(self, mode, ids, expected):
        """Only a location the user can see, one for fixed, two to four for rotation."""
        assert devices.validate_location_choice(mode, ids, ['a', 'b', 'c', 'd', 'e']) == expected


class TestDisplay:
    DIM = {'start': '22:00', 'end': '07:00', 'brightness_pct': 10}

    @pytest.mark.parametrize(
        'value, expected',
        [
            ({'brightness_pct': 80, 'dim': None}, {'brightness_pct': 80, 'dim': None, 'rotation': 0, 'carousel': None}),
            ({'brightness_pct': 5}, {'brightness_pct': 5, 'dim': None, 'rotation': 0, 'carousel': None}),
            (
                {'brightness_pct': 100, 'dim': DIM, 'extra': 1},
                {'brightness_pct': 100, 'dim': DIM, 'rotation': 0, 'carousel': None},
            ),
            (
                {
                    'brightness_pct': 60,
                    'dim': {**DIM, 'start': '06:00', 'end': '08:30'},
                    'rotation': 90,
                    'carousel': None,
                },
                'same',
            ),
            ({'brightness_pct': 10, 'dim': DIM, 'rotation': 180, 'carousel': {'interval_s': 20}}, 'same'),
            ({'brightness_pct': 80, 'dim': None, 'rotation': 270, 'carousel': None}, 'same'),
            ({'brightness_pct': 80, 'dim': None, 'rotation': 0, 'carousel': {'interval_s': 10}}, 'same'),
            ({'brightness_pct': 80, 'dim': None, 'rotation': 0, 'carousel': {'interval_s': 300}}, 'same'),
            (
                {'brightness_pct': 80, 'carousel': {'interval_s': 30, 'extra': 1}},
                {'brightness_pct': 80, 'dim': None, 'rotation': 0, 'carousel': {'interval_s': 30}},
            ),
            ({'brightness_pct': 80, 'carousel': {'interval_s': 9}}, None),
            ({'brightness_pct': 80, 'carousel': {'interval_s': 301}}, None),
            ({'brightness_pct': 80, 'carousel': {'interval_s': 20.5}}, None),
            ({'brightness_pct': 80, 'carousel': {'interval_s': '20'}}, None),
            ({'brightness_pct': 80, 'carousel': {'interval_s': True}}, None),
            ({'brightness_pct': 80, 'carousel': {}}, None),
            ({'brightness_pct': 80, 'carousel': 20}, None),
            ({'brightness_pct': 80, 'dim': DIM, 'carousel': 'on'}, None),
            ({'brightness_pct': 80, 'rotation': 45}, None),
            ({'brightness_pct': 80, 'rotation': '90'}, None),
            ({'brightness_pct': 80, 'rotation': True}, None),
            ({'brightness_pct': 80, 'rotation': None}, None),
            ({'brightness_pct': 4}, None),
            ({'brightness_pct': 101}, None),
            ({'brightness_pct': True}, None),
            ({'brightness_pct': 50.5}, None),
            ({'brightness_pct': '80'}, None),
            ({}, None),
            ('80', None),
            ({'brightness_pct': 80, 'dim': 'night'}, None),
            ({'brightness_pct': 80, 'dim': {**DIM, 'start': '24:00'}}, None),
            ({'brightness_pct': 80, 'dim': {**DIM, 'end': '7:00'}}, None),
            ({'brightness_pct': 80, 'dim': {**DIM, 'end': '22:00'}}, None),
            ({'brightness_pct': 80, 'dim': {**DIM, 'brightness_pct': 90}}, None),
            ({'brightness_pct': 80, 'dim': {**DIM, 'brightness_pct': 0}}, None),
        ],
    )
    def test_validation(self, value, expected):
        """Brightness 5-100, a non-empty HH:MM window that may cross midnight, dimming never brightens,
        a quarter-turn rotation (0 when absent), a carousel off or turning every 10 to 300 seconds (off when absent)."""
        assert devices.validate_display(value) == (value if expected == 'same' else expected)

    def test_a_device_never_edited_gets_the_defaults(self):
        """A device with no (or a corrupt) display record shows the firmware defaults."""
        assert devices.display_settings({'id': 'x'}) == devices.DEFAULT_DISPLAY
        assert devices.display_settings({'id': 'x', 'display': {'brightness_pct': 1}}) == devices.DEFAULT_DISPLAY

    def test_update_stores_the_settings(self, user):
        """Display settings are saved on the device and read back as they were sent."""
        result = _pair(user.user_id)
        settings = {'brightness_pct': 70, 'dim': self.DIM, 'rotation': 90, 'carousel': {'interval_s': 45}}
        updated = devices.update_device(user.user_id, result['device']['id'], display=settings)
        assert devices.display_settings(updated) == settings
        assert devices.display_settings(devices.list_devices(user.user_id)[0]) == settings


class TestTouch:
    def test_first_visit_and_firmware_are_recorded(self, user):
        """The summary call records when the screen was seen and its firmware."""
        result = _pair(user.user_id)
        device = devices.list_devices(user.user_id)[0]
        devices.touch_device(user.user_id, device, '0.2.0')
        stored = devices.list_devices(user.user_id)[0]
        assert stored['last_seen_at'] is not None
        assert stored['firmware'] == '0.2.0'
        assert result['device']['id'] == stored['id']

    def test_visits_are_throttled(self, user):
        """Within a minute of the last record, the same firmware writes nothing."""
        _pair(user.user_id)
        device = devices.list_devices(user.user_id)[0]
        now = datetime.now(UTC)
        devices.touch_device(user.user_id, device, None, now=now)
        device = devices.list_devices(user.user_id)[0]
        revision = documents_revision()
        devices.touch_device(user.user_id, device, None, now=now + timedelta(seconds=10))
        assert documents_revision() == revision

    def test_an_unreadable_last_visit_is_overwritten(self, user):
        """A stored last visit that is not a date counts as stale and is replaced."""
        _pair(user.user_id)
        device = {**devices.list_devices(user.user_id)[0], 'last_seen_at': 'yesterday'}
        now = datetime(2026, 12, 12, 21, 0, tzinfo=UTC)
        devices.touch_device(user.user_id, device, None, now=now)
        assert devices.list_devices(user.user_id)[0]['last_seen_at'] == '2026-12-12T21:00:00+00:00'

    def test_a_failed_visit_record_does_not_fail_the_request(self, user, monkeypatch):
        """A database error while recording the visit is logged, never raised to the screen."""
        _pair(user.user_id)
        device = devices.list_devices(user.user_id)[0]

        def broken(*_args, **_kwargs):
            raise RuntimeError('database is locked')

        monkeypatch.setattr(devices, '_modify_device', broken)
        devices.touch_device(user.user_id, device, '0.3.0')


def documents_revision():
    from db.engine import get_revision

    return get_revision(f'doc:{devices.DOCUMENT_KIND}')


class TestExport:
    def test_the_export_drops_token_hashes(self):
        """A token hash is a credential: "Download my data" leaves it out."""
        data = {'devices': [{'id': 'a', 'name': 'Desk', 'token_hash': 'abc'}]}
        assert devices.export_document(data) == {'devices': [{'id': 'a', 'name': 'Desk'}]}

    def test_account_deletion_removes_the_devices(self):
        """Deleting an account deletes its screens (right to erasure)."""
        from utils.auth import user_manager

        created = user_manager.create_user(f'display_{uuid.uuid4().hex[:8]}', 'password123', 'user')
        result = _pair(created.user_id)
        user_manager.delete_user(created.user_id)
        assert documents.get_document(created.user_id, devices.DOCUMENT_KIND) is None
        assert devices.authenticate(result['token']) is None
