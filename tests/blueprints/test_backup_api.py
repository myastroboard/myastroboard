"""Admin backup and restore over HTTP: what the answers say, and what a restore leaves readable."""

import io
import json
import zipfile

import pytest

from db import settings_store
from utils import app_settings, backup_archive

OLD_CONFIG = {
    'locations': [{'id': 'loc-1', 'name': 'Jardin', 'is_install_default': True}],
    'connectors': {
        'myastroshine': {
            'enabled': False,
            'url': 'http://shine.example:8002',
            'token': 'mas_old-token',
            'signing_secret': 'old-secret',
        }
    },
}


def _restore(client, members):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w') as archive:
        for name, content in members.items():
            archive.writestr(name, content if isinstance(content, bytes) else json.dumps(content))
    buf.seek(0)
    return client.post('/api/backup/restore', data={'file': (buf, 'backup.zip')}, content_type='multipart/form-data')


def test_a_backup_and_a_restore_do_not_run_together(client_admin):
    """Each would work on files the other one is changing: the second is asked to come back later."""
    before = settings_store.get_setting('config')
    with backup_archive.exclusive() as acquired:
        assert acquired
        assert client_admin.get('/api/backup/download').status_code == 409
        assert _restore(client_admin, {'config.json': OLD_CONFIG}).status_code == 409
    assert settings_store.get_setting('config') == before
    assert _restore(client_admin, {'config.json': OLD_CONFIG}).status_code == 200


def test_the_credentials_of_an_old_backup_do_not_reach_the_configuration(client_admin):
    """Neither the configuration sent to the browser nor the next backup holds them."""
    assert _restore(client_admin, {'config.json': OLD_CONFIG}).status_code == 200

    shown = client_admin.get('/api/config').get_data(as_text=True)
    exported = client_admin.get('/api/config/export').get_data(as_text=True)
    with zipfile.ZipFile(io.BytesIO(client_admin.get('/api/backup/download').data)) as archive:
        backed_up = ''.join(archive.read(name).decode('utf-8', 'replace') for name in archive.namelist())
    assert 'Jardin' in shown and 'Jardin' in backed_up
    for secret in ('mas_old-token', 'old-secret'):
        assert secret not in shown
        assert secret not in exported
        assert secret not in backed_up


def test_an_ordinary_restore_has_nothing_to_check(client_admin):
    answer = _restore(client_admin, {'app_settings.json': {'log_retention_days': 12}}).get_json()
    assert answer['status'] == 'success'
    assert (answer['accounts'], answer['screens_left_out']) == ([], 0)
    assert (answer['pictures_not_cleaned'], answer['proxy_trust_left_out']) == (0, False)
    assert answer['public_pages_closed'] is False


def test_public_pages_are_closed_at_once(client_admin):
    """The pages stop answering with the restore, not at the next start, even without settings in the archive."""
    app_settings.save_app_settings({**app_settings.get_app_settings(), 'public_pages_enabled': True})
    answer = _restore(client_admin, {'config.json': OLD_CONFIG}).get_json()
    assert answer['public_pages_closed'] is True
    assert app_settings.get_app_settings()['public_pages_enabled'] is False


def test_the_answer_says_what_to_check(client_admin, monkeypatch):
    """Every notice reaches the page, and never a credential."""
    report = backup_archive.RestoreReport(
        restored=3,
        accounts=[{'username': 'bob', 'changes': ['password']}],
        screens_left_out=2,
        pictures_not_cleaned=1,
        proxy_trust_left_out=True,
        public_pages_closed=True,
    )
    monkeypatch.setattr(backup_archive, 'apply_restore', lambda *_args: report)
    answer = _restore(client_admin, {'app_settings.json': {}})
    assert answer.status_code == 200
    assert {key: value for key, value in answer.get_json().items() if key not in ('message', 'status')} == {
        'restored': 3,
        'skipped': 0,
        'accounts': [{'username': 'bob', 'changes': ['password']}],
        'screens_left_out': 2,
        'pictures_not_cleaned': 1,
        'proxy_trust_left_out': True,
        'public_pages_closed': True,
    }


def test_a_restore_that_cannot_be_done_says_why(client_admin, monkeypatch):
    """Not enough disk space, or a file that cannot be read: a reason, not an internal error."""
    report = backup_archive.RestoreReport(error='Not enough free disk space')
    monkeypatch.setattr(backup_archive, 'apply_restore', lambda *_args: report)
    answer = _restore(client_admin, {'app_settings.json': {}})
    assert answer.status_code == 400
    assert answer.get_json() == {'error': 'Not enough free disk space'}


@pytest.mark.parametrize('payload', [b'{', [], 'text'])
def test_an_unreadable_record_is_refused(client_admin, payload):
    before = settings_store.get_setting('config')
    assert _restore(client_admin, {'config.json': payload}).status_code == 400
    assert settings_store.get_setting('config') == before


def test_a_member_cannot_restore(client_user):
    assert _restore(client_user, {'config.json': OLD_CONFIG}).status_code == 403
