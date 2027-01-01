"""Admin backup ZIP: built from the database, restored into it, compatible with 1.6 archives."""

import io
import json
import os
import zipfile

import pytest
from sqlalchemy import delete

from db import documents, engine, schema, settings_store, users_store
from tests.utils.test_backup_files import clean_picture, picture_with_position
from utils import app_settings, backup_archive, backup_files, instance_identity, mqtt_connections

ALICE = '11111111-1111-4111-8111-111111111111'
BOB = '22222222-2222-4222-8222-222222222222'
CAROL = '33333333-3333-4333-8333-333333333333'


def _user(user_id, username, role='user'):
    return {
        'user_id': user_id,
        'username': username,
        'password_hash': 'pbkdf2:sha256:x',
        'role': role,
        'created_at': '2026-01-01T00:00:00+00:00',
    }


@pytest.fixture
def media_dirs(tmp_path, monkeypatch):
    """Picture and attachment directories of this test."""
    from observation import astrodex, observation_sessions

    images = tmp_path / 'astrodex' / 'images'
    monkeypatch.setattr(astrodex, 'ASTRODEX_DIR', str(tmp_path / 'astrodex'))
    monkeypatch.setattr(astrodex, 'ASTRODEX_IMAGES_DIR', str(images))
    monkeypatch.setattr(observation_sessions, 'OBSERVATION_SESSIONS_DIR', str(tmp_path / 'observation_sessions'))
    monkeypatch.setattr(instance_identity, 'INSTANCE_DIR', str(tmp_path / 'instance'))
    images.mkdir(parents=True)
    return {
        'images': images,
        'attachments': tmp_path / 'observation_sessions' / 'attachments',
        'instance': tmp_path / 'instance',
    }


@pytest.fixture
def populated(media_dirs):
    with engine.transaction() as conn:
        conn.execute(delete(schema.users))
    users_store.upsert_users([_user(ALICE, 'alice', 'admin'), _user(BOB, 'bob')])
    settings_store.put_setting('config', {'locations': [{'id': 'loc-1', 'name': 'Jardin'}]})
    settings_store.put_setting('app_settings', {'log_retention_days': 30})
    settings_store.put_setting('security_settings', {'trusted_networks': ['10.0.0.0/8']})
    settings_store.put_setting('connectors_secrets', {'mqtt': {'password': 'secret'}})
    documents.put_document(ALICE, 'astrodex', {'username': 'alice', 'items': [{'id': 'i', 'name': 'M 31'}]})
    documents.put_document(ALICE, 'equipment.cameras', {'items': [{'id': 'cam', 'name': 'ASI533'}]})
    documents.put_document(BOB, 'wishlist', {'username': 'bob', 'items': []})
    documents.put_document(ALICE, 'plan', {'user_id': ALICE, 'plan': None}, doc_key='default')
    (media_dirs['images'] / f'{ALICE}_m31.jpg').write_bytes(b'jpeg')
    return media_dirs


def _archive(members, **options):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w', **options) as archive:
        for name, content in members.items():
            archive.writestr(name, content if isinstance(content, (bytes, str)) else json.dumps(content))
    return buf.getvalue()


def _plan(blob):
    with zipfile.ZipFile(io.BytesIO(blob)) as archive:
        return backup_archive.plan_restore(archive)


def _state():
    """Everything a failed restore must leave as it was."""
    return (
        users_store.get_all_users(),
        settings_store.get_setting('config'),
        settings_store.get_setting('app_settings'),
        settings_store.get_setting('connectors_secrets'),
        documents.list_documents('astrodex'),
        documents.list_documents('wishlist'),
    )


def _backup_bytes():
    buf = io.BytesIO()
    backup_archive.write_backup(buf)
    return buf.getvalue()


def _restore(blob):
    with zipfile.ZipFile(io.BytesIO(blob)) as archive:
        plan = backup_archive.plan_restore(archive)
        return backup_archive.apply_restore(archive, plan)


def test_backup_uses_the_pre_1_7_layout_and_leaves_secrets_out(populated):
    with zipfile.ZipFile(io.BytesIO(_backup_bytes())) as archive:
        names = set(archive.namelist())
        users = json.loads(archive.read('users.json'))

    assert {
        'config.json',
        'app_settings.json',
        'users.json',
        f'astrodex/{ALICE}_astrodex.json',
        f'equipments/{ALICE}_cameras.json',
        f'wishlist/{BOB}_wishlist.json',
        f'astrodex/images/{ALICE}_m31.jpg',
    } == names
    assert set(users) == {ALICE, BOB}
    # Plans, security settings and secrets are never part of a backup
    assert not any(name.startswith('projects/') for name in names)


def test_round_trip_restores_everything_and_drops_newer_data(populated):
    blob = _backup_bytes()
    # Changes made after the backup
    documents.put_document(ALICE, 'astrodex', {'username': 'alice', 'items': []})
    documents.put_document(BOB, 'astrodex', {'username': 'bob', 'items': [{'id': 'x', 'name': 'NGC 7000'}]})
    users_store.upsert_users([_user('33333333-3333-4333-8333-333333333333', 'carol')])
    (populated['images'] / 'stray.jpg').write_bytes(b'new')
    settings_store.put_setting('config', {'locations': []})

    report = _restore(blob)

    assert report.skipped == []
    assert set(users_store.get_all_users()) == {ALICE, BOB}
    assert documents.get_document(ALICE, 'astrodex')['items'] == [{'id': 'i', 'name': 'M 31'}]
    assert documents.get_document(BOB, 'astrodex') is None
    assert settings_store.get_setting('config') == {'locations': [{'id': 'loc-1', 'name': 'Jardin'}]}
    assert sorted(os.listdir(populated['images'])) == [f'{ALICE}_m31.jpg']
    # Not in the archive, so untouched by the restore
    assert settings_store.get_setting('connectors_secrets') == {'mqtt': {'password': 'secret'}}
    assert documents.get_document(ALICE, 'plan', 'default') == {'user_id': ALICE, 'plan': None}


def test_the_identity_of_the_instance_survives_a_round_trip(populated):
    """Its name and description are settings, its logo files: the three come back together."""
    settings_store.put_setting('app_settings', {'instance_name': 'Club Orion', 'instance_description': 'Hello'})
    instance_identity.set_logo(clean_picture())
    before = instance_identity.get_identity()
    assert before.logo
    blob = _backup_bytes()

    settings_store.put_setting('app_settings', {})
    app_settings.reload_app_settings()
    instance_identity.set_logo(clean_picture((200, 0, 0)))
    report = _restore(blob)
    app_settings.reload_app_settings()

    assert report.skipped == []
    assert instance_identity.get_identity() == before
    assert sorted(os.listdir(populated['instance'])) == sorted(
        f'{before.logo}_{variant}.png' for variant in instance_identity.LOGO_VARIANTS
    )


def test_restores_a_1_6_archive(populated):
    """A ZIP written by 1.6 (files straight from the data directory) restores as is."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w') as archive:
        archive.writestr('users.json', json.dumps({ALICE: _user(ALICE, 'alice', 'admin')}))
        archive.writestr(f'astrodex/{ALICE}_astrodex.json', json.dumps({'username': 'alice', 'items': []}))
        archive.writestr('astrodex/myastroshine_consumed_handoffs.json', '{}')  # ignored
        archive.writestr(f'astrodex/images/{ALICE}_new.jpg', b'jpeg')
        archive.writestr('equipments/', b'')  # directory entry

    report = _restore(buf.getvalue())

    assert set(users_store.get_all_users()) == {ALICE}
    assert documents.get_document(ALICE, 'astrodex') == {'username': 'alice', 'items': []}
    assert documents.get_document(BOB, 'wishlist') is None  # bob is gone, with his data
    assert sorted(os.listdir(populated['images'])) == [f'{ALICE}_new.jpg']
    assert report.restored == 3


def test_documents_of_unknown_users_are_skipped(populated):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w') as archive:
        archive.writestr(f'wishlist/{BOB}_wishlist.json', json.dumps({'username': 'bob', 'items': []}))
        archive.writestr('wishlist/44444444-4444-4444-8444-444444444444_wishlist.json', '{"items": []}')

    report = _restore(buf.getvalue())

    assert report.skipped == ['wishlist/44444444-4444-4444-8444-444444444444_wishlist.json']


@pytest.mark.parametrize(
    'name, payload, message',
    [
        ('config.json', '{nope', 'config.json is not valid JSON'),
        ('config.json', '[1, 2]', 'config.json is not a JSON object'),
        ('users.json', '{nope', 'users.json is not valid JSON'),
        ('users.json', '{"x": {"user_id": "y"}}', 'users.json is invalid'),
        (f'astrodex/{ALICE}_astrodex.json', '"text"', 'is not a JSON object'),
    ],
)
def test_invalid_members_reject_the_whole_archive(populated, name, payload, message):
    before = users_store.get_all_users()
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w') as archive:
        archive.writestr(name, payload)

    with zipfile.ZipFile(io.BytesIO(buf.getvalue())) as archive:
        plan = backup_archive.plan_restore(archive)
    assert message in (plan.error or '')
    assert users_store.get_all_users() == before


def test_unsafe_binary_paths_are_sanitized(populated):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w') as archive:
        archive.writestr('astrodex/images/../../escape.jpg', b'x')

    _restore(buf.getvalue())

    root = populated['images'].parent.parent
    assert not (root / 'escape.jpg').exists()
    assert os.listdir(populated['images']) == [f'{ALICE}_m31.jpg']  # the traversal member is dropped


def test_empty_archive_plan(populated):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w') as archive:
        archive.writestr('readme.txt', 'hello')
    with zipfile.ZipFile(io.BytesIO(buf.getvalue())) as archive:
        assert backup_archive.plan_restore(archive).empty


def test_plans_in_an_archive_are_ignored(populated):
    """Plans are working data, never restored, even from an archive that carries them."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w') as archive:
        archive.writestr(f'projects/{ALICE}_plan_my_night.json', '{"plan": null}')
    with zipfile.ZipFile(io.BytesIO(buf.getvalue())) as archive:
        assert backup_archive.plan_restore(archive).empty


def test_backup_without_accounts_has_no_users_file(media_dirs):
    with engine.transaction() as conn:
        conn.execute(delete(schema.users))
    with zipfile.ZipFile(io.BytesIO(_backup_bytes())) as archive:
        assert 'users.json' not in archive.namelist()


def test_myastrodisplay_screens_survive_a_move_to_a_new_host(populated):
    """Paired screens are backed up with their token hashes, so an instance restored on another host
    (no account in common) keeps them working."""
    device = {'id': 'd1', 'name': 'Desk', 'token_hash': 'a' * 64}
    documents.put_document(BOB, 'myastrodisplay', {'devices': [device]})
    settings_store.put_setting('myastrodisplay_pairings', {'x': {'code': '123456'}})
    blob = _backup_bytes()
    with zipfile.ZipFile(io.BytesIO(blob)) as archive:
        names = set(archive.namelist())
    assert f'myastrodisplay/{BOB}_devices.json' in names
    # Pending pairing codes are short-lived and never backed up
    assert not any('pairing' in name for name in names)

    with engine.transaction() as conn:
        for user_id in (ALICE, BOB):
            users_store.delete_user(user_id)
        conn.execute(delete(schema.users))
    users_store.upsert_users([_user(CAROL, 'admin', 'admin')])
    report = _restore(blob)
    assert documents.get_document(BOB, 'myastrodisplay') == {'devices': [device]}
    assert report.screens_left_out == 0
    assert report.accounts == []  # every account is new there: nothing to point out


def test_a_screen_disconnected_since_the_backup_stays_disconnected(populated):
    """Its token was withdrawn, by its user or with a new password: only the screens still paired
    come back, with the settings of the backup."""
    kept = {'id': 'd1', 'name': 'Desk', 'token_hash': 'a' * 64}
    lost = {'id': 'd2', 'name': 'Lent', 'token_hash': 'b' * 64}
    documents.put_document(BOB, 'myastrodisplay', {'devices': [kept, lost, 'odd']})
    documents.put_document(ALICE, 'myastrodisplay', {'devices': [{'id': 'd3', 'token_hash': 'c' * 64}]})
    blob = _backup_bytes()
    documents.put_document(BOB, 'myastrodisplay', {'devices': [{**kept, 'name': 'Renamed'}]})
    documents.delete_document(ALICE, 'myastrodisplay')

    report = _restore(blob)

    assert documents.get_document(BOB, 'myastrodisplay') == {'devices': [kept]}
    assert documents.get_document(ALICE, 'myastrodisplay') == {'devices': []}
    assert report.screens_left_out == 2


def test_the_token_of_a_screen_only_counts_for_its_own_account(populated):
    """A token paired by one account does not bring back a screen of another."""
    device = {'id': 'd1', 'name': 'Desk', 'token_hash': 'a' * 64}
    documents.put_document(BOB, 'myastrodisplay', {'devices': [device]})
    blob = _backup_bytes()
    documents.delete_document(BOB, 'myastrodisplay')
    documents.put_document(ALICE, 'myastrodisplay', {'devices': [device]})
    assert _restore(blob).screens_left_out == 1
    assert documents.get_document(BOB, 'myastrodisplay') == {'devices': []}


def test_fits_mappings_survive_a_backup_round_trip(populated):
    """The FITS import's remembered cameras and names are backed up and restored."""
    mappings = {'equipment': [{'id': 'm1', 'telescop': 'S50_1', 'combination_id': 'c1'}], 'objects': []}
    documents.put_document(BOB, 'fits_mappings', mappings)
    blob = _backup_bytes()
    with zipfile.ZipFile(io.BytesIO(blob)) as archive:
        assert f'fits_import/{BOB}_mappings.json' in archive.namelist()

    documents.delete_document(BOB, 'fits_mappings')
    _restore(blob)
    assert documents.get_document(BOB, 'fits_mappings') == mappings


def test_imaging_projects_survive_a_backup_round_trip(populated):
    """Imaging projects are backed up and restored like the wishlist."""
    projects = {'projects': [{'id': 'p1', 'name': 'M 42', 'status': 'active', 'goal_minutes': 600}]}
    documents.put_document(BOB, 'imaging_projects', projects)
    blob = _backup_bytes()
    with zipfile.ZipFile(io.BytesIO(blob)) as archive:
        assert f'imaging_projects/{BOB}_projects.json' in archive.namelist()

    documents.delete_document(BOB, 'imaging_projects')
    _restore(blob)
    assert documents.get_document(BOB, 'imaging_projects') == projects


@pytest.mark.parametrize('nested', ['[' * 500 + ']' * 500, 'NaN', '1e999'])
def test_values_stored_before_the_checks_do_not_stop_the_backup(populated, nested):
    """A row of an earlier version may hold a value JSON does not have, or one nested without end:
    the archive is still made, valid, and restores the rest of the record."""
    with engine.transaction() as conn:
        conn.exec_driver_sql(
            'UPDATE astrodex_items SET data = ?', ('{"id": "i", "name": "M 31", "notes": ' + nested + '}',)
        )

    blob = _backup_bytes()

    def refuse(name):
        raise AssertionError(f'{name} in the archive')

    with zipfile.ZipFile(io.BytesIO(blob)) as archive:
        for name in archive.namelist():
            if name.endswith('.json'):
                json.loads(archive.read(name), parse_constant=refuse)
    _restore(blob)
    assert documents.get_document(ALICE, 'astrodex')['items'][0]['name'] == 'M 31'


# --- What a restore must not bring back ------------------------------------------------------


OLD_CONFIG = {
    'locations': [{'id': 'loc-1', 'name': 'Jardin'}],
    'connectors': {
        'myastroshine': {
            'enabled': True,
            'url': 'http://shine.example:8002',
            'token': 'mas_old-token',
            'signing_secret': 'old-secret',
        },
        'mqtt': {'enabled': True, 'url': 'mqtt://broker.example', 'username': 'mab', 'password': 'old-password'},
    },
}


def test_credentials_of_an_old_configuration_go_to_the_secrets_store(populated):
    """Versions 1.4.1 to 1.5.0 kept them in the configuration, which the whole backup carries: they
    keep working, out of the configuration."""
    settings_store.put_setting('connectors_secrets', {})
    _restore(_archive({'config.json': OLD_CONFIG}))

    stored = json.dumps(settings_store.get_setting('config'))
    for secret in ('mas_old-token', 'old-secret', 'old-password'):
        assert secret not in stored
    assert settings_store.get_setting('config')['connectors']['myastroshine']['url'] == 'http://shine.example:8002'
    assert settings_store.get_setting('connectors_secrets') == {
        'myastroshine': {'token': 'mas_old-token', 'signing_secret': 'old-secret'},
        'mqtt_connection:home-assistant': {'password': 'old-password', 'server': 'mqtt://broker.example:1883'},
    }


def test_the_password_of_a_broker_stays_with_it(populated):
    """A configuration that names another broker does not send it the password kept on the instance."""
    connection = {'id': 'c1', 'name': 'Home', 'url': 'mqtts://now.example', 'username': 'mab', 'tls_insecure': False}
    config = {'locations': OLD_CONFIG['locations']}
    created, _error = mqtt_connections.create_connection(config, {**connection, 'password': 'current-password'})
    settings_store.put_setting('config', config)
    assert mqtt_connections.connection_password(created) == 'current-password'

    config['mqtt_connections'] = [{**created, 'url': 'mqtts://former.example'}]
    _restore(_archive({'config.json': config}))
    restored = settings_store.get_setting('config')['mqtt_connections'][0]
    assert restored['url'] == 'mqtts://former.example'
    assert mqtt_connections.connection_password(restored) == ''


def test_an_address_comes_back_without_the_credentials_it_held(populated):
    """Older versions accepted them in the address of a connector, which every account can see."""
    connectors = {'allsky': {'enabled': True, 'url': 'http://admin:hunter2@sky.example/allsky/'}}
    _restore(_archive({'config.json': {'locations': OLD_CONFIG['locations'], 'connectors': connectors}}))
    assert settings_store.get_setting('config')['connectors']['allsky']['url'] == 'http://sky.example/allsky/'


def test_the_credentials_of_the_instance_win_over_those_of_the_backup(populated):
    """They may have been renewed since."""
    settings_store.put_setting('connectors_secrets', {'myastroshine': {'token': 'mas_new-token'}})
    _restore(_archive({'config.json': OLD_CONFIG}))
    assert settings_store.get_setting('connectors_secrets')['myastroshine'] == {
        'token': 'mas_new-token',
        'signing_secret': 'old-secret',
    }


@pytest.mark.parametrize('module', ['connector_secrets', 'mqtt_connections'])
def test_nothing_is_restored_when_the_credentials_cannot_be_moved(populated, monkeypatch, module):
    """The configuration is never stored with a credential in it."""
    settings_store.put_setting('connectors_secrets', {})
    before = _state()
    monkeypatch.setattr(f'utils.{module}.save_secrets', lambda *_args: False)
    with pytest.raises(RuntimeError):
        _restore(_archive({'config.json': OLD_CONFIG}))
    assert _state() == before


@pytest.mark.parametrize('trusted_here', [True, False, None])
def test_the_trust_in_a_proxy_stays_the_one_of_the_host(populated, trusted_here):
    """It says what stands in front of this host, which a backup of another one cannot know."""
    here = {} if trusted_here is None else {'trust_proxy_headers': trusted_here}
    settings_store.put_setting('app_settings', here)
    report = _restore(_archive({'app_settings.json': {'trust_proxy_headers': not trusted_here, 'log_level': 'DEBUG'}}))
    assert settings_store.get_setting('app_settings') == {**here, 'log_level': 'DEBUG'}
    assert report.proxy_trust_left_out is not bool(trusted_here)


def test_the_address_of_the_proxy_stays_the_one_of_the_host(populated):
    """The proxy of another host has another address, and an archive cannot take the limit away."""
    settings_store.put_setting('app_settings', {'trust_proxy_headers': True, 'proxy_addresses': ['10.0.0.1']})
    for archived in ([], ['192.168.1.66']):
        report = _restore(_archive({'app_settings.json': {'proxy_addresses': archived}}))
        assert settings_store.get_setting('app_settings')['proxy_addresses'] == ['10.0.0.1']
        assert report.proxy_trust_left_out is False


def test_the_trust_in_a_proxy_is_not_in_a_backup(populated):
    settings_store.put_setting(
        'app_settings',
        {'trust_proxy_headers': True, 'proxy_addresses': ['10.0.0.1'], 'log_retention_days': 30},
    )
    with zipfile.ZipFile(io.BytesIO(_backup_bytes())) as archive:
        assert json.loads(archive.read('app_settings.json')) == {'log_retention_days': 30}


@pytest.mark.parametrize('open_in_backup, open_here', [(True, True), (True, False), (False, True)])
def test_a_restore_never_leaves_public_pages_on(populated, open_in_backup, open_here):
    """A page closed, or a picture withdrawn, after the backup would be back on the Internet at once."""
    page = {'public_page': {'enabled': True, 'slug': 'my-page'}}
    users_store.upsert_users([{**_user(BOB, 'bob'), 'profile': page}])
    settings_store.put_setting('app_settings', {'log_retention_days': 30, 'public_pages_enabled': open_in_backup})
    blob = _backup_bytes()
    users_store.upsert_users([{**_user(BOB, 'bob'), 'profile': {'public_page': {'enabled': False, 'slug': ''}}}])
    settings_store.put_setting('app_settings', {'log_retention_days': 30, 'public_pages_enabled': open_here})

    report = _restore(blob)

    assert settings_store.get_setting('app_settings') == {'log_retention_days': 30, 'public_pages_enabled': False}
    assert report.public_pages_closed is open_in_backup
    # What the member chose is theirs: it applies again when the administrator says so
    assert users_store.get_all_users()[BOB]['profile'] == page


def test_an_archive_without_app_settings_closes_public_pages_too(populated):
    settings_store.put_setting('app_settings', {'public_pages_enabled': True})
    report = _restore(_archive({f'astrodex/{ALICE}_astrodex.json': {'username': 'alice', 'items': []}}))
    assert settings_store.get_setting('app_settings') == {'public_pages_enabled': False}
    assert report.public_pages_closed is True


def test_accounts_that_get_an_access_back_are_reported(populated):
    """The administrator learns whose way in is an earlier one, by account."""
    accounts = {
        ALICE: _user(ALICE, 'alice', 'admin'),
        BOB: {**_user(BOB, 'bob'), 'totp_enabled': True, 'totp_secret': 'OLD'},
        CAROL: _user(CAROL, 'carol'),
    }
    users_store.upsert_users(accounts.values())
    blob = _backup_bytes()
    users_store.delete_user(CAROL)
    users_store.upsert_users(
        [
            {
                **accounts[BOB],
                'password_hash': 'scrypt:new',
                'role': 'read-only',
                'account_scope': 'local',
                'totp_secret': 'NEW',
            }
        ]
    )

    assert _restore(blob).accounts == [
        {'username': 'bob', 'changes': ['role', 'password', 'two_factor', 'networks']},
        {'username': 'carol', 'changes': ['returned']},
    ]
    assert _restore(blob).accounts == []  # a second time, nothing changes any more


def test_restored_pictures_and_attachments_lose_their_position(populated):
    blob = _archive(
        {
            f'astrodex/images/{ALICE}_garden.jpg': picture_with_position(),
            f'astrodex/images/{ALICE}_torn.jpg': b'torn',
            f'observation_sessions/attachments/{ALICE}_setup.jpg': picture_with_position(),
        }
    )
    report = _restore(blob)
    assert report.pictures_not_cleaned == 1
    for path in (populated['images'] / f'{ALICE}_garden.jpg', populated['attachments'] / f'{ALICE}_setup.jpg'):
        assert b'SERIAL-12345' not in path.read_bytes()


# --- Files of accounts that are not in the backup --------------------------------------------


@pytest.fixture
def avatars(tmp_path, monkeypatch):
    from utils import user_identity

    directory = tmp_path / 'avatars'
    directory.mkdir()
    monkeypatch.setattr(user_identity, 'AVATARS_DIR', str(directory))
    return directory


def test_an_account_absent_from_the_backup_leaves_no_file(populated, avatars):
    """The archive holds no picture (made before the first one): the files of the others stay, those
    of the accounts it removes go, older names without an account id included."""
    images, attachments = populated['images'], populated['attachments']
    attachments.mkdir(parents=True)
    for path in (
        images / f'{BOB}_m42.jpg',
        images / 'bob_m45.jpg',
        images / 'alice_m1.jpg',
        images / 'shared_m2.jpg',
        attachments / f'{BOB}_notes.pdf',
        avatars / f'{BOB}_avatar_1.webp',
        avatars / f'{ALICE}_avatar_1.webp',
    ):
        path.write_bytes(b'x')

    def _item(*names):
        return {'items': [{'id': 'i', 'name': 'M 42', 'pictures': [{'id': name, 'filename': name} for name in names]}]}

    documents.put_document(BOB, 'astrodex', _item(f'{BOB}_m42.jpg', 'bob_m45.jpg', 'shared_m2.jpg'))
    documents.put_document(ALICE, 'astrodex', _item('alice_m1.jpg', 'shared_m2.jpg'))

    _restore(
        _archive(
            {
                'users.json': {ALICE: _user(ALICE, 'alice', 'admin')},
                f'astrodex/{ALICE}_astrodex.json': _item('alice_m1.jpg', 'shared_m2.jpg'),
            }
        )
    )

    assert sorted(os.listdir(images)) == [f'{ALICE}_m31.jpg', 'alice_m1.jpg', 'shared_m2.jpg']
    assert os.listdir(attachments) == []
    assert os.listdir(avatars) == [f'{ALICE}_avatar_1.webp']


def test_files_of_unknown_accounts_are_not_restored(populated):
    """Like their records: nobody could see or delete them."""
    report = _restore(
        _archive(
            {
                'users.json': {ALICE: _user(ALICE, 'alice', 'admin')},
                f'astrodex/images/{ALICE}_m31.jpg': clean_picture(),
                f'astrodex/images/{BOB}_m42.jpg': clean_picture(),
                'astrodex/images/alice_m1.jpg': clean_picture(),
            }
        )
    )
    assert sorted(os.listdir(populated['images'])) == [f'{ALICE}_m31.jpg', 'alice_m1.jpg']
    assert report.skipped == [f'astrodex/images/{BOB}_m42.jpg']


# --- A restore that fails, a backup that meets a deletion ------------------------------------


def test_a_failure_in_the_database_keeps_every_picture(populated, monkeypatch):
    before = _state()
    blob = _archive(
        {
            'users.json': {ALICE: _user(ALICE, 'renamed', 'admin')},
            f'astrodex/{ALICE}_astrodex.json': {'items': []},
            f'astrodex/images/{ALICE}_new.jpg': clean_picture(),
        }
    )

    def _fail(*_args, **_options):
        raise OSError('disk')

    monkeypatch.setattr(documents, 'put_document', _fail)
    with pytest.raises(OSError):
        _restore(blob)
    assert _state() == before
    assert os.listdir(populated['images']) == [f'{ALICE}_m31.jpg']


def test_a_damaged_picture_file_in_the_archive_changes_nothing(populated):
    before = _state()
    blob = bytearray(
        _archive(
            {
                'users.json': {ALICE: _user(ALICE, 'renamed', 'admin')},
                f'astrodex/images/{ALICE}_new.jpg': clean_picture(),
            }
        )
    )
    blob[blob.index(clean_picture()[:20]) + 5] ^= 0xFF

    report = _restore(bytes(blob))

    assert f'{ALICE}_new.jpg cannot be read' in (report.error or '')
    assert report.restored == 0
    assert _state() == before
    assert os.listdir(populated['images']) == [f'{ALICE}_m31.jpg']


def test_a_picture_deleted_during_the_backup_is_left_out(populated, monkeypatch):
    (populated['images'] / f'{ALICE}_zz.jpg').write_bytes(b'jpeg')
    listed = backup_files.stored_files

    def _then_deleted(directory):
        names = list(listed(directory))
        if directory == str(populated['images']):
            (populated['images'] / f'{ALICE}_m31.jpg').unlink()
        return names

    monkeypatch.setattr(backup_archive, 'stored_files', _then_deleted)
    with zipfile.ZipFile(io.BytesIO(_backup_bytes())) as archive:
        names = archive.namelist()
        assert archive.testzip() is None
    assert f'astrodex/images/{ALICE}_zz.jpg' in names
    assert f'astrodex/images/{ALICE}_m31.jpg' not in names


def test_a_file_dated_before_1980_does_not_stop_the_backup(populated):
    """A small host without a clock starts in 1970."""
    os.utime(populated['images'] / f'{ALICE}_m31.jpg', (0, 0))
    with zipfile.ZipFile(io.BytesIO(_backup_bytes())) as archive:
        assert archive.read(f'astrodex/images/{ALICE}_m31.jpg') == b'jpeg'


# --- What an archive may hold ----------------------------------------------------------------


@pytest.mark.parametrize('user_id', ['../../elsewhere', 'a/b', 'a_b', 'x' * 8 + '\n'])
def test_an_account_id_must_be_a_plain_name(populated, user_id):
    """It starts the name of every file of the account."""
    plan = _plan(_archive({'users.json': {user_id: _user(user_id, 'mallory')}}))
    assert 'account id' in (plan.error or '')


@pytest.mark.parametrize('method', [zipfile.ZIP_BZIP2, zipfile.ZIP_LZMA])
def test_only_the_usual_compression_is_read(populated, method):
    for name in ('config.json', f'astrodex/images/{ALICE}_m31.jpg'):
        assert 'unsupported compression' in (_plan(_archive({name: b'{}'}, compression=method)).error or '')


def test_a_protected_archive_is_refused(populated):
    blob = bytearray(_archive({'config.json': b'{}'}))
    blob[blob.index(b'PK\x01\x02') + 8] |= 1  # the "encrypted" flag of the directory entry
    assert 'protected by a password' in (_plan(bytes(blob)).error or '')


def test_the_size_of_the_records_is_bounded(populated, monkeypatch):
    """All together, from the sizes the archive announces: nothing is unpacked beyond it."""
    monkeypatch.setattr(backup_archive, 'MAX_RECORDS_BYTES', 1000)
    members = {f'wishlist/{user_id}_wishlist.json': {'items': [], 'note': 'x' * 600} for user_id in (ALICE, BOB)}
    blob = _archive(members, compression=zipfile.ZIP_DEFLATED)
    assert 'larger than' in (_plan(blob).error or '')
    # Pictures and members that are not part of a backup do not count
    assert _plan(_archive({f'astrodex/images/{ALICE}_a.jpg': b'x' * 5000, 'other.bin': b'x' * 5000})).error is None


def test_a_member_that_unpacks_to_more_than_announced_is_refused(populated):
    blob = bytearray(_archive({'config.json': '{"a": "' + 'x' * 100_000 + '"}'}, compression=zipfile.ZIP_DEFLATED))
    for signature, offset in ((b'PK\x03\x04', 22), (b'PK\x01\x02', 24)):
        start = blob.index(signature) + offset
        blob[start : start + 4] = (50).to_bytes(4, 'little')
    assert 'not valid JSON' in (_plan(bytes(blob)).error or '')


def test_a_location_with_an_unusable_id_gets_a_new_one(populated):
    """An id names folders: whatever the archive holds, the application only ever sees plain names."""
    from utils.repo_config import get_all_locations, load_config

    ids = ['../../elsewhere', '..', 'C:', 'a\\b', 'x' * 200, 7, 'loc-1', 'My garden']
    _restore(_archive({'config.json': {'locations': [{'id': value, 'name': str(value)} for value in ids]}}))
    by_name = {location['name']: location['id'] for location in get_all_locations(load_config())}
    assert by_name['loc-1'] == 'loc-1'
    assert by_name['My garden'] == 'My garden'
    for value in ids[:6]:
        assert by_name[str(value)].count('-') == 4  # a new UUID
    assert by_name == {location['name']: location['id'] for location in get_all_locations(load_config())}


# --- One at a time ---------------------------------------------------------------------------


def test_an_interrupted_restore_is_cleaned_up_unless_one_is_running(populated):
    working = populated['images'] / backup_files.WORKING_DIR
    working.mkdir()
    with backup_archive.exclusive() as acquired:
        assert acquired
        with backup_archive.exclusive() as again:
            assert not again
        backup_archive.clear_interrupted_restore()
        assert working.exists()
    backup_archive.clear_interrupted_restore()
    assert not working.exists()
