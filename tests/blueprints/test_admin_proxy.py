"""The address of the reverse proxy in App settings -> Configuration (GET / POST /api/admin/app-settings)."""

import sys
import types

import pytest

from utils import app_settings
from utils.auth import user_manager

if 'psutil' not in sys.modules:
    sys.modules['psutil'] = types.ModuleType('psutil')

from app import app
from tests.session_helpers import fill_session

URL = '/api/admin/app-settings'
PROXY = '192.168.1.10'
INVALID_KEY = 'settings.app_settings_proxy_addresses_invalid'


@pytest.fixture
def client():
    app.config['TESTING'] = True
    saved = dict(app_settings.get_app_settings())
    with app.test_client() as test_client:
        with test_client.session_transaction() as session:
            fill_session(session, user_manager.get_user_by_username('admin'))
        yield test_client
    app_settings.save_app_settings(saved)


def _store(**settings):
    app_settings.save_app_settings({**app_settings.get_app_settings(), **settings})


def test_the_addresses_are_saved_in_one_form(client):
    response = client.post(URL, json={'trusted_proxy_addresses': [' 192.168.1.10', '172.18.0.1/16', PROXY]})
    assert response.status_code == 200
    assert client.get(URL).get_json()['trusted_proxy_addresses'] == [PROXY, '172.18.0.0/16']


@pytest.mark.parametrize('submitted', ['192.168.1.10', None, ['proxy.lan'], [PROXY, '']])
def test_an_invalid_list_is_a_400_and_changes_nothing(client, submitted):
    _store(trusted_proxy_addresses=[PROXY], log_retention_days=30)
    response = client.post(URL, json={'trusted_proxy_addresses': submitted, 'log_retention_days': 60})
    assert response.status_code == 400
    assert response.get_json()['error_key'] == INVALID_KEY
    settings = app_settings.get_app_settings()
    assert (settings['trusted_proxy_addresses'], settings['log_retention_days']) == ([PROXY], 30)


def test_other_settings_keep_the_addresses(client):
    _store(trusted_proxy_addresses=[PROXY])
    assert client.post(URL, json={'search_engine_indexing': False}).status_code == 200
    assert app_settings.get_app_settings()['trusted_proxy_addresses'] == [PROXY]


@pytest.mark.parametrize('stored', ['nonsense', ['nonsense'], None])
def test_saving_another_section_never_opens_an_unreadable_list(client, stored):
    """The page sends every setting back: an unreadable list must not become "any address"."""
    _store(trusted_proxy_addresses=stored)
    page = client.get(URL).get_json()
    assert page['trusted_proxy_addresses'] == stored
    response = client.post(URL, json={**page, 'log_retention_days': 45})
    assert response.status_code == 400
    assert app_settings.get_app_settings()['trusted_proxy_addresses'] == stored


@pytest.mark.parametrize(
    'before, after, restart',
    [
        ((True, []), (True, [PROXY]), True),
        ((True, [PROXY]), (True, []), True),
        ((True, [PROXY]), (True, [PROXY]), False),
        ((False, []), (False, [PROXY]), False),
        ((False, [PROXY]), (True, [PROXY]), True),
        ((False, []), (True, []), True),
        ((True, []), (False, []), True),
    ],
)
def test_a_restart_is_asked_when_it_changes_who_is_trusted(client, before, after, restart):
    _store(trust_proxy_headers=before[0], trusted_proxy_addresses=before[1])
    body = {'trust_proxy_headers': after[0], 'trusted_proxy_addresses': after[1]}
    assert client.post(URL, json=body).get_json() == {'status': 'success', 'requires_restart': restart}


def test_the_page_learns_which_proxy_it_came_through(client):
    """The address of the connection, whatever the headers say."""
    _store(trusted_proxy_addresses=['172.18.0.0/16'])

    def proxy_seen(peer, **headers):
        page = client.get(URL, environ_overrides={'REMOTE_ADDR': peer}, headers=headers).get_json()
        return page['proxy_address'], page['proxy_address_listed']

    forwarded = {'X-Forwarded-For': '203.0.113.7'}
    assert proxy_seen('172.18.0.2', **forwarded) == ('172.18.0.2', True)
    assert proxy_seen('192.168.1.10', **forwarded) == ('192.168.1.10', False)
    assert proxy_seen('192.168.1.50') == (None, False)
