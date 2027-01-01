"""Opening and setting a public page, and keeping a picture off it, over HTTP."""

import uuid

import pytest

from app import app
from observation import astrodex
from tests.session_helpers import fill_session
from utils import app_settings, repo_config
from utils.auth import user_manager

ROUTE = '/api/profile/public-page'


@pytest.fixture(autouse=True)
def allowed():
    """The admin lets members open a page."""
    _settings(public_pages_enabled=True)
    app.config['TESTING'] = True


def _settings(**changes):
    app_settings.save_app_settings({**app_settings.get_app_settings(), **changes})


def _signed_in(role='user', name=None):
    name = name or f'member-{uuid.uuid4().hex[:8]}'
    user_manager.create_user(name, 'password-123', role)
    user = user_manager.get_user_by_username(name)
    client = app.test_client()
    with client.session_transaction() as session:
        fill_session(session, user)
    return client, user


def _with_picture(user, tmp_path, monkeypatch):
    monkeypatch.setattr(astrodex, 'ASTRODEX_IMAGES_DIR', str(tmp_path))
    item = astrodex.create_astrodex_item(user.user_id, {'name': 'M 31'})
    filename = f'{user.user_id}_{uuid.uuid4()}.jpg'
    (tmp_path / filename).write_bytes(b'x')
    picture = astrodex.add_picture_to_item(user.user_id, item['id'], {'filename': filename, 'date': '2026-11-12'})
    return f'/api/astrodex/items/{item["id"]}/pictures/{picture["id"]}'


class TestAccess:
    def test_needs_an_account_that_may_write(self):
        assert app.test_client().get(ROUTE).status_code == 401
        assert app.test_client().put(ROUTE, json={}).status_code == 401
        client, _user = _signed_in('read-only')
        assert client.get(ROUTE).status_code == 403
        assert client.put(ROUTE, json={'enabled': True, 'slug': 'my-page'}).status_code == 403

    def test_a_request_from_another_site_is_refused(self):
        client, user = _signed_in()
        response = client.put(
            ROUTE, json={'enabled': True, 'slug': 'my-page'}, headers={'Sec-Fetch-Site': 'cross-site'}
        )
        assert response.status_code == 403
        assert user_manager.get_user_by_id(user.user_id).profile['public_page']['enabled'] is False

    def test_it_changes_the_page_of_the_caller_only(self):
        client, user = _signed_in()
        _other_client, other = _signed_in()
        client.put(ROUTE, json={'enabled': True, 'slug': 'my-page', 'user_id': other.user_id, 'role': 'admin'})
        assert user_manager.get_user_by_id(user.user_id).profile['public_page']['slug'] == 'my-page'
        assert user_manager.get_user_by_id(user.user_id).role == 'user'
        assert user_manager.get_user_by_id(other.user_id).profile['public_page']['slug'] == ''


class TestSettings:
    def test_open_change_close(self):
        client, _user = _signed_in()
        first = client.get(ROUTE).get_json()
        assert first['allowed'] is True
        assert first['settings']['enabled'] is False
        opened = client.put(ROUTE, json={'enabled': True, 'slug': 'My-Page ', 'title': 'Hello', 'show_stats': True})
        assert opened.status_code == 200
        settings = opened.get_json()['settings']
        assert (settings['enabled'], settings['slug'], settings['title']) == (True, 'my-page', 'Hello')
        assert app.test_client().get('/u/my-page').status_code == 200
        assert client.put(ROUTE, json={'enabled': False}).get_json()['settings']['title'] == 'Hello'
        assert app.test_client().get('/u/my-page').status_code == 404

    @pytest.mark.parametrize(
        'body, key',
        [
            ({'enabled': True}, 'public_page.error_slug_required'),
            ({'slug': 'a/b'}, 'public_page.error_slug_invalid'),
            ({'slug': '../admin'}, 'public_page.error_slug_invalid'),
            ({'slug': 'ab'}, 'public_page.error_slug_invalid'),
            ({'slug': '-abc'}, 'public_page.error_slug_invalid'),
            ({'title': 'x' * 61}, 'public_page.error_text_length'),
            ({'about': 'x' * 601}, 'public_page.error_text_length'),
            ({'enabled': 'yes'}, 'profile.error_invalid'),
            ({'title': ['x']}, 'profile.error_invalid'),
            ({'location_id': 'not-mine'}, 'profile.error_invalid'),
            (['x'], 'profile.error_invalid'),
        ],
    )
    def test_what_is_not_valid_is_refused_and_changes_nothing(self, body, key):
        client, user = _signed_in()
        response = client.put(ROUTE, json=body)
        assert response.status_code == 400
        assert response.get_json()['error_key'] == key
        page = user_manager.get_user_by_id(user.user_id).profile['public_page']
        assert (page['enabled'], page['slug'], page['title']) == (False, '', '')

    def test_an_address_never_gives_a_login_name_away(self):
        """Neither the caller's nor, without saying so, somebody else's."""
        _signed_in(name='Jean.Dupont')
        client, _user = _signed_in(name='Anna Keller')
        own = client.put(ROUTE, json={'slug': 'anna-keller'}).get_json()
        assert own['error_key'] == 'public_page.error_slug_login_name'
        other = client.put(ROUTE, json={'slug': 'jean-dupont'}).get_json()
        taken_client, _user = _signed_in()
        taken_client.put(ROUTE, json={'slug': 'my-page'})
        taken = client.put(ROUTE, json={'slug': 'my-page'}).get_json()
        assert other == taken
        assert taken['error_key'] == 'public_page.error_slug_taken'

    def test_a_login_name_never_becomes_the_address_of_a_page(self, client_admin):
        """The same rule from the other side: a new account, a new name, the member's own included."""
        slug = f'sky-{uuid.uuid4().hex[:8]}'
        client, owner = _signed_in()
        assert client.put(ROUTE, json={'slug': slug}).status_code == 200
        _client, other = _signed_in()
        name = slug.replace('-', '.').upper()

        answers = [client_admin.post('/api/users', json={'username': name, 'password': 'password-123', 'role': 'user'})]
        answers += [client_admin.put(f'/api/users/{u.user_id}', json={'username': name}) for u in (owner, other)]

        for answer in answers:
            assert answer.status_code == 400
            assert answer.get_json()['error_key'] == 'users.username_is_public_address'
        assert user_manager.get_user_by_username(name) is None

    def test_only_a_site_of_the_member_can_be_chosen(self):
        client, user = _signed_in()
        listed = client.get(ROUTE).get_json()['locations']
        assert listed
        response = client.put(ROUTE, json={'location_id': listed[0]['id'], 'show_conditions': True})
        assert response.get_json()['settings']['location_id'] == listed[0]['id']
        assert set(listed[0]) == {'id', 'name'}

    def test_turned_off_by_the_admin_it_can_still_be_closed(self):
        client, _user = _signed_in()
        client.put(ROUTE, json={'enabled': True, 'slug': 'my-page'})
        _settings(public_pages_enabled=False)
        refused = client.put(ROUTE, json={'enabled': True})
        assert refused.status_code == 403
        assert refused.get_json()['error_key'] == 'public_page.error_disabled'
        assert client.put(ROUTE, json={'enabled': False}).get_json()['settings']['enabled'] is False

    @pytest.mark.parametrize(
        'address, notice',
        [
            ('https://sky.example.org', None),
            ('http://sky.example.org', 'http'),
            ('http://192.168.1.20:5000', 'local'),
            ('https://board.local', 'local'),
            ('http://astro:5000', 'local'),
            ('http://[fd00::5]:5000', 'local'),
        ],
    )
    def test_says_when_the_address_is_not_ready_to_be_shared(self, address, notice):
        client, _user = _signed_in()
        _settings(external_base_url=address)
        payload = client.get(ROUTE).get_json()
        assert payload['address_notice'] == notice
        assert payload['base_url'] == f'{address}/u/'


class TestPicture:
    def _own(self, client):
        return client.get(ROUTE).get_json()['pictures'][0]

    def test_a_picture_is_excluded_and_put_back(self, tmp_path, monkeypatch):
        client, user = _signed_in()
        path = _with_picture(user, tmp_path, monkeypatch)
        assert self._own(client)['excluded'] is False
        answer = client.put(path, json={'public_excluded': True}).get_json()
        assert answer['picture']['public_excluded'] is True
        assert self._own(client)['excluded'] is True
        answer = client.put(path, json={'public_excluded': False}).get_json()
        assert 'public_excluded' not in answer['picture']
        assert self._own(client)['excluded'] is False

    def test_another_change_leaves_it_excluded(self, tmp_path, monkeypatch):
        """From the edit form of somebody whose page is closed, which does not show the box."""
        client, user = _signed_in()
        path = _with_picture(user, tmp_path, monkeypatch)
        client.put(path, json={'public_excluded': True})
        assert client.put(path, json={'date': '2026-11-13'}).status_code == 200
        assert self._own(client) | {'excluded': True, 'date': '2026-11-13'} == self._own(client)

    def test_excluded_from_the_start(self, tmp_path, monkeypatch):
        """A new picture is on an open page at once: the form that adds it can prevent it."""
        client, user = _signed_in()
        path = _with_picture(user, tmp_path, monkeypatch)
        item_path, _picture_id = path.rsplit('/', 1)
        filename = f'{user.user_id}_{uuid.uuid4()}.jpg'
        (tmp_path / filename).write_bytes(b'x')
        added = client.post(item_path, json={'filename': filename, 'public_excluded': True}).get_json()['picture']
        assert added['public_excluded'] is True
        filename = f'{user.user_id}_{uuid.uuid4()}.jpg'
        (tmp_path / filename).write_bytes(b'x')
        assert 'public_excluded' not in client.post(item_path, json={'filename': filename}).get_json()['picture']

    @pytest.mark.parametrize('value', ['true', 1, None, ['x']])
    def test_needs_a_clear_answer(self, tmp_path, monkeypatch, value):
        client, user = _signed_in()
        path = _with_picture(user, tmp_path, monkeypatch)
        assert client.put(path, json={'public_excluded': value}).status_code == 400
        assert client.post(path.rsplit('/', 1)[0], json={'public_excluded': value}).status_code == 400

    def test_not_the_picture_of_somebody_else(self, tmp_path, monkeypatch):
        owner_client, owner = _signed_in()
        path = _with_picture(owner, tmp_path, monkeypatch)
        owner_client.put(path, json={'public_excluded': True})
        client, _user = _signed_in()
        assert client.put(path, json={'public_excluded': False}).status_code == 404
        read_only, _user = _signed_in('read-only')
        assert read_only.put(path, json={'public_excluded': False}).status_code == 403
        assert app.test_client().put(path, json={'public_excluded': False}).status_code == 401
        assert self._own(owner_client)['excluded'] is True

    def test_the_astrodex_offers_it_only_when_it_would_show(self, tmp_path, monkeypatch):
        client, user = _signed_in()
        _with_picture(user, tmp_path, monkeypatch)
        assert client.get('/api/astrodex').get_json()['public_gallery_open'] is False
        client.put(ROUTE, json={'enabled': True, 'slug': 'my-page'})
        assert client.get('/api/astrodex').get_json()['public_gallery_open'] is True
        config = repo_config.load_config()
        config.setdefault('astrodex', {})['private'] = True
        repo_config.save_config(config)
        assert client.get('/api/astrodex').get_json()['public_gallery_open'] is False


class TestAdmin:
    SETTINGS = '/api/admin/app-settings'

    def test_refused_while_an_administrator_has_the_default_password(self):
        """A public address brings visitors to the sign-in page too."""
        _settings(public_pages_enabled=False)
        client, _user = _signed_in('admin')
        assert any(user.is_admin() and user.is_using_default_password() for user in user_manager.all_users())
        refused = client.post(self.SETTINGS, json={'public_pages_enabled': True})
        assert refused.status_code == 400
        assert refused.get_json()['error_key'] == 'settings.public_pages_default_password'
        assert app_settings.public_pages_enabled() is False

        for user in user_manager.all_users():
            if user.is_using_default_password():
                user_manager.update_user(user.user_id, password='a-new-password')
        assert client.post(self.SETTINGS, json={'public_pages_enabled': True}).status_code == 200
        assert app_settings.public_pages_enabled() is True
        assert client.get(self.SETTINGS).get_json()['public_pages_enabled'] is True

    @pytest.mark.parametrize('value', ['true', 1, None, 'false'])
    def test_only_true_turns_it_on(self, value):
        _settings(public_pages_enabled=False)
        client, _user = _signed_in('admin')
        client.post(self.SETTINGS, json={'public_pages_enabled': value})
        assert app_settings.public_pages_enabled() is False

    def test_saving_other_settings_leaves_it_alone(self):
        client, _user = _signed_in('admin')
        client.post(self.SETTINGS, json={'instance_name': 'Club'})
        assert app_settings.public_pages_enabled() is True

    def test_the_list_of_accounts_shows_the_open_pages(self):
        member_client, member = _signed_in()
        member_client.put(ROUTE, json={'enabled': True, 'slug': 'my-page'})
        admin_client, admin = _signed_in('admin')
        listed = {user['user_id']: user['public_page_path'] for user in admin_client.get('/api/users').get_json()}
        assert listed[member.user_id] == '/u/my-page'
        assert listed[admin.user_id] is None

    def test_resetting_a_profile_closes_the_page(self):
        member_client, member = _signed_in()
        member_client.put(ROUTE, json={'enabled': True, 'slug': 'my-page', 'about': 'text'})
        admin_client, _admin = _signed_in('admin')
        assert admin_client.delete(f'/api/users/{member.user_id}/profile').status_code == 200
        page = user_manager.get_user_by_id(member.user_id).profile['public_page']
        assert (page['enabled'], page['slug'], page['about']) == (False, '', '')
