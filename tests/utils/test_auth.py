"""Tests for authentication user management rules."""

import json
import os
import re
import uuid
from unittest.mock import patch

import pyotp
import pytest
from sqlalchemy import select
from werkzeug.security import check_password_hash, generate_password_hash

from db import documents, engine
from tests.session_helpers import MISSING_ACCOUNT, fill_session
from utils import auth, user_data
from utils.lru_cache import LruCache
from utils.repo_config import get_user_location_prefs


@pytest.fixture
def isolated_user_manager():
    """A fresh UserManager over this test's own database (see conftest.isolated_database)."""
    return auth.UserManager()


def _empty_users_table():
    """Remove every account, as on the very first start of an install."""
    from sqlalchemy import delete

    from db import engine, schema

    with engine.transaction() as conn:
        conn.execute(delete(schema.users))


def test_admin_can_delete_default_admin_if_not_self(isolated_user_manager):
    manager = isolated_user_manager

    default_admin = manager.get_user_by_username("admin")
    acting_admin = manager.create_user("supervisor", "secret", auth.ROLE_ADMIN)

    manager.delete_user(default_admin.user_id, current_user_id=acting_admin.user_id)

    assert manager.get_user_by_id(default_admin.user_id) is None


def test_admin_cannot_delete_own_account(isolated_user_manager):
    manager = isolated_user_manager

    acting_admin = manager.create_user("owner", "secret", auth.ROLE_ADMIN)

    with pytest.raises(ValueError, match="Cannot delete your own account"):
        manager.delete_user(acting_admin.user_id, current_user_id=acting_admin.user_id)


def test_change_own_password_updates_only_current_user(isolated_user_manager):
    manager = isolated_user_manager

    alice = manager.create_user("alice", "old-secret", "user")
    bob = manager.create_user("bob", "bob-secret", "user")

    old_bob_hash = manager.get_user_by_id(bob.user_id).password_hash

    manager.change_own_password(alice.user_id, "old-secret", "new-secret")

    updated_alice = manager.get_user_by_id(alice.user_id)
    updated_bob = manager.get_user_by_id(bob.user_id)

    assert check_password_hash(updated_alice.password_hash, "new-secret")
    assert updated_bob.password_hash == old_bob_hash


def test_change_own_password_rejects_wrong_current_password(isolated_user_manager):
    manager = isolated_user_manager
    user = manager.create_user("alice", "old-secret", "user")

    old_hash = manager.get_user_by_id(user.user_id).password_hash

    with pytest.raises(ValueError, match="Current password is incorrect"):
        manager.change_own_password(user.user_id, "bad-secret", "new-secret")

    unchanged_user = manager.get_user_by_id(user.user_id)
    assert unchanged_user.password_hash == old_hash


def test_validate_users_json_data_rejects_mismatched_user_id():
    is_valid, error_msg = auth.UserManager.validate_users_json_data(
        {
            "abc": {
                "user_id": "def",
                "username": "alice",
                "password_hash": "hash",
                "role": "user",
                "created_at": "2026-03-12T00:00:00",
            }
        }
    )

    assert not is_valid
    assert "mismatched user_id" in error_msg


def test_update_user_preferences_updates_only_target_user(isolated_user_manager):
    manager = isolated_user_manager
    alice = manager.create_user("alice", "alice-secret", "user")
    bob = manager.create_user("bob", "bob-secret", "user")

    manager.update_user_preferences(alice.user_id, {"time_format": "24h", "density": "compact"})

    alice_prefs = manager.get_user_preferences(alice.user_id)
    bob_prefs = manager.get_user_preferences(bob.user_id)

    assert alice_prefs["time_format"] == "24h"
    assert alice_prefs["density"] == "compact"
    assert bob_prefs["time_format"] == "auto"
    assert bob_prefs["density"] == "comfortable"


def test_update_user_preferences_rejects_invalid_values(isolated_user_manager):
    manager = isolated_user_manager
    user = manager.create_user("alice", "alice-secret", "user")

    with pytest.raises(ValueError, match="Invalid time_format"):
        manager.update_user_preferences(user.user_id, {"time_format": "invalid-format"})


# ===========================================================================
# User model tests
# ===========================================================================


class TestUserModel:
    def test_user_id_auto_generated(self):
        u = auth.User(username='alice', password_hash='hash', role=auth.ROLE_USER)
        assert u.user_id is not None
        assert len(u.user_id) > 0

    def test_user_id_provided_used(self):
        u = auth.User(username='alice', password_hash='hash', role=auth.ROLE_USER, user_id='custom-id')
        assert u.user_id == 'custom-id'

    def test_to_dict_roundtrip(self):
        u = auth.User(username='alice', password_hash='hash', role=auth.ROLE_USER, user_id='u1')
        d = u.to_dict()
        assert d['username'] == 'alice'
        assert d['user_id'] == 'u1'
        assert d['role'] == auth.ROLE_USER

    def test_from_dict_roundtrip(self):
        d = {
            'user_id': 'u2',
            'username': 'bob',
            'password_hash': 'hash2',
            'role': auth.ROLE_ADMIN,
            'created_at': '2026-01-01T00:00:00Z',
            'last_login': None,
            'preferences': None,
            'push_subscriptions': None,
        }
        u = auth.User.from_dict(d)
        assert u.username == 'bob'
        assert u.role == auth.ROLE_ADMIN
        assert u.user_id == 'u2'

    def test_is_admin_true(self):
        u = auth.User(username='admin', password_hash='h', role=auth.ROLE_ADMIN)
        assert u.is_admin() is True
        assert u.is_user() is False

    def test_is_user_true(self):
        u = auth.User(username='alice', password_hash='h', role=auth.ROLE_USER)
        assert u.is_user() is True
        assert u.is_admin() is False

    def test_read_only_role_is_neither_user_nor_admin(self):
        u = auth.User(username='viewer', password_hash='h', role=auth.ROLE_READ_ONLY)
        assert u.is_user() is False
        assert u.is_admin() is False

    def test_is_using_default_password_true(self):
        u = auth.User(
            username=auth.DEFAULT_ADMIN_USERNAME,
            password_hash=generate_password_hash(auth.DEFAULT_ADMIN_PASSWORD),
            role=auth.ROLE_ADMIN,
        )
        assert u.is_using_default_password() is True

    def test_is_using_default_password_false_changed(self):
        u = auth.User(
            username=auth.DEFAULT_ADMIN_USERNAME,
            password_hash=generate_password_hash('changed!'),
            role=auth.ROLE_ADMIN,
        )
        assert u.is_using_default_password() is False

    def test_is_using_default_password_hashes_once_per_password_hash(self, monkeypatch):
        """The scrypt check runs once per stored hash, then again only after a password change."""
        calls = []
        real_check = auth.check_password_hash

        def counting_check(password_hash, password):
            calls.append(password_hash)
            return real_check(password_hash, password)

        monkeypatch.setattr(auth, 'check_password_hash', counting_check)
        monkeypatch.setattr(auth, '_default_password_checks', LruCache(10))
        u = auth.User(
            username=auth.DEFAULT_ADMIN_USERNAME,
            password_hash=generate_password_hash(auth.DEFAULT_ADMIN_PASSWORD),
            role=auth.ROLE_ADMIN,
        )
        assert [u.is_using_default_password() for _ in range(3)] == [True, True, True]
        assert len(calls) == 1
        u.password_hash = generate_password_hash('changed!')
        assert u.is_using_default_password() is False
        assert len(calls) == 2

    @pytest.mark.parametrize('username', ['Admin', 'maintainer'])
    def test_is_using_default_password_whatever_the_account_is_called(self, username):
        """Renaming the first account leaves its password as it was."""
        u = auth.User(
            username=username,
            password_hash=generate_password_hash(auth.DEFAULT_ADMIN_PASSWORD),
            role=auth.ROLE_ADMIN,
        )
        assert u.is_using_default_password() is True

    def test_check_password_correct(self):
        u = auth.User(username='alice', password_hash=generate_password_hash('secret'), role=auth.ROLE_USER)
        assert u.check_password('secret') is True

    def test_check_password_wrong(self):
        u = auth.User(username='alice', password_hash=generate_password_hash('secret'), role=auth.ROLE_USER)
        assert u.check_password('wrong') is False

    def test_preferences_defaults_when_none(self):
        u = auth.User(username='alice', password_hash='h', role=auth.ROLE_USER, preferences=None)
        assert u.preferences == auth.DEFAULT_USER_PREFERENCES

    def test_preferences_copy_on_init(self):
        prefs = {
            'startup_main_tab': 'skytonight',
            'time_format': 'auto',
            'density': 'comfortable',
            'theme_mode': 'auto',
            'first_day_of_week': 'monday',
            'language': 'en',
            'startup_subtab': 'astro-weather',
            'notifications': {},
        }
        u = auth.User(username='alice', password_hash='h', role=auth.ROLE_USER, preferences=prefs)
        # Mutation of original doesn't affect user
        prefs['startup_main_tab'] = 'changed'
        assert u.preferences['startup_main_tab'] == 'skytonight'

    def test_push_subscriptions_default_empty_list(self):
        u = auth.User(username='alice', password_hash='h', role=auth.ROLE_USER)
        assert u.push_subscriptions == []

    def test_push_subscriptions_stored(self):
        subs = [{'endpoint': 'https://example.com/push/123'}]
        u = auth.User(username='alice', password_hash='h', role=auth.ROLE_USER, push_subscriptions=subs)
        assert u.push_subscriptions == subs


# ===========================================================================
# UserManager tests
# ===========================================================================


class TestUserManagerLoadSave:
    def test_load_users_creates_default_admin_when_table_empty(self):
        _empty_users_table()
        manager = auth.UserManager()
        admin = manager.get_user_by_username(auth.DEFAULT_ADMIN_USERNAME)
        assert admin is not None
        assert admin.role == auth.ROLE_ADMIN

    def test_no_default_admin_while_legacy_users_file_waits(self, tmp_path, monkeypatch):
        """A users.json not imported yet must never be shadowed by a fresh admin/admin."""
        _empty_users_table()
        monkeypatch.setenv('DATA_DIR', str(tmp_path))
        (tmp_path / 'users.json').write_text('{}', encoding='utf-8')
        manager = auth.UserManager()
        assert manager.users == {}

    def test_no_default_admin_in_maintenance_mode(self, monkeypatch):
        _empty_users_table()
        monkeypatch.setattr(auth.db_bootstrap, 'is_maintenance', lambda: True)
        manager = auth.UserManager()
        assert manager.users == {}

    def test_load_users_reads_existing_rows(self):
        manager1 = auth.UserManager()
        manager1.create_user('bob', 'bob-pass', auth.ROLE_USER)

        manager2 = auth.UserManager()
        assert manager2.get_user_by_username('bob') is not None

    def test_load_users_handles_invalid_row(self):
        from db import users_store

        # A row lacking password_hash/created_at fails validation
        users_store.upsert_users([{'user_id': 'uid1', 'username': 'bad', 'role': 'user'}])
        manager = auth.UserManager()
        assert manager.users == {}

    def test_load_users_handles_invalid_role(self):
        from db import users_store

        users_store.upsert_users(
            [{'user_id': 'uid1', 'username': 'bad', 'role': 'emperor', 'password_hash': 'x', 'created_at': 'now'}]
        )
        manager = auth.UserManager()
        assert manager.users == {}

    def test_save_users_persists_to_database(self, isolated_user_manager):
        from db import users_store

        alice = isolated_user_manager.create_user('alice', 'alice-pass', auth.ROLE_USER)
        assert users_store.get_user(alice.user_id)['username'] == 'alice'

    def test_save_users_writes_only_changed_users(self, isolated_user_manager, monkeypatch):
        from db import users_store

        alice = isolated_user_manager.create_user('alice', 'alice-pass', auth.ROLE_USER)
        written = []
        real_upsert = users_store.upsert_users

        def _recording_upsert(users):
            users = list(users)
            written.extend(user['username'] for user in users)
            real_upsert(users)

        monkeypatch.setattr(users_store, 'upsert_users', _recording_upsert)
        isolated_user_manager.update_user(alice.user_id, role=auth.ROLE_READ_ONLY)
        assert written == ['alice']
        written.clear()
        isolated_user_manager.save_users()
        assert written == []


class TestUserManagerReloadIfChanged:
    def test_reload_when_another_worker_saves(self):
        manager = auth.UserManager()
        other = auth.UserManager()
        other.create_user('alice', 'alice-pass', auth.ROLE_USER)
        assert manager.get_user_by_username('alice') is not None

    def test_reload_after_another_worker_deletes_a_user(self):
        manager = auth.UserManager()
        admin = manager.get_user_by_username(auth.DEFAULT_ADMIN_USERNAME)
        alice = manager.create_user('alice', 'alice-pass', auth.ROLE_USER)
        other = auth.UserManager()
        other.delete_user(alice.user_id, current_user_id=admin.user_id)
        assert manager.get_user_by_id(alice.user_id) is None

    def test_invalidate_cache_forces_reload(self):
        manager = auth.UserManager()
        manager.users = {}
        manager.invalidate_cache()
        assert manager.get_user_by_username(auth.DEFAULT_ADMIN_USERNAME) is not None

    def test_reload_handles_exception_gracefully(self, monkeypatch):
        from db import users_store

        manager = auth.UserManager()

        def _boom():
            raise OSError('fail')

        monkeypatch.setattr(users_store, 'users_revision', _boom)
        # Should not raise
        manager._reload_users_if_changed()


class TestUserManagerCreate:
    def test_create_user_success(self, isolated_user_manager):
        manager = isolated_user_manager
        user = manager.create_user('newuser', 'password123', auth.ROLE_USER)
        assert user.username == 'newuser'
        assert user.role == auth.ROLE_USER

    def test_create_user_duplicate_raises(self, isolated_user_manager):
        manager = isolated_user_manager
        manager.create_user('alice', 'pass', auth.ROLE_USER)
        with pytest.raises(ValueError, match='already exists'):
            manager.create_user('alice', 'pass2', auth.ROLE_USER)

    def test_create_user_invalid_role_raises(self, isolated_user_manager):
        manager = isolated_user_manager
        with pytest.raises(ValueError, match='Invalid role'):
            manager.create_user('baduser', 'pass', 'superadmin')

    def test_create_user_all_roles(self, isolated_user_manager):
        manager = isolated_user_manager
        for role in [auth.ROLE_ADMIN, auth.ROLE_USER, auth.ROLE_READ_ONLY]:
            user = manager.create_user(f'user_{role}', 'pass', role)
            assert user.role == role

    def test_create_user_attributes_all_existing_locations(self, isolated_user_manager, monkeypatch):
        """New users see every location that already exists by default - an
        admin can manually exclude specific ones afterward, rather than
        having to attribute each location by hand."""
        manager = isolated_user_manager
        monkeypatch.setattr(
            'utils.repo_config.load_config',
            lambda: {'locations': [{'id': 'loc-a'}, {'id': 'loc-b'}]},
        )

        user = manager.create_user('newuser', 'password123', auth.ROLE_USER)

        assert sorted(user.preferences['location']['attributed_location_ids']) == ['loc-a', 'loc-b']

    def test_create_user_no_locations_leaves_empty_attribution(self, isolated_user_manager, monkeypatch):
        manager = isolated_user_manager
        monkeypatch.setattr('utils.repo_config.load_config', lambda: {'locations': []})

        user = manager.create_user('newuser2', 'password123', auth.ROLE_USER)

        assert user.preferences['location']['attributed_location_ids'] == []

    def test_create_user_survives_location_lookup_failure(self, isolated_user_manager, monkeypatch):
        """User creation itself must not fail just because the location
        lookup did (e.g. config unavailable at that instant)."""
        manager = isolated_user_manager
        monkeypatch.setattr('utils.repo_config.load_config', lambda: (_ for _ in ()).throw(RuntimeError('boom')))

        user = manager.create_user('newuser3', 'password123', auth.ROLE_USER)

        assert user.preferences['location']['attributed_location_ids'] == []

    def test_create_user_does_not_mutate_shared_default_preferences(self, isolated_user_manager, monkeypatch):
        """DEFAULT_USER_PREFERENCES['location'] is shared by shallow-copy
        reference across every user until reassigned - creating a user with
        locations to attribute must not corrupt that shared default for
        whoever gets created next."""
        manager = isolated_user_manager
        monkeypatch.setattr('utils.repo_config.load_config', lambda: {'locations': [{'id': 'loc-a'}]})

        manager.create_user('first_user', 'password123', auth.ROLE_USER)

        assert auth.DEFAULT_USER_PREFERENCES['location']['attributed_location_ids'] == []


class TestUserManagerGetUser:
    def test_get_user_by_username_returns_none_for_missing(self, isolated_user_manager):
        assert isolated_user_manager.get_user_by_username('nobody') is None

    def test_get_user_by_id_returns_none_for_missing(self, isolated_user_manager):
        assert isolated_user_manager.get_user_by_id('nonexistent-id') is None

    def test_get_user_backwards_compat(self, isolated_user_manager):
        admin = isolated_user_manager.get_user(auth.DEFAULT_ADMIN_USERNAME)
        assert admin is not None

    def test_list_users_does_not_include_password(self, isolated_user_manager):
        manager = isolated_user_manager
        manager.create_user('alice', 'pass', auth.ROLE_USER)
        users = manager.list_users()
        assert all('password_hash' not in u for u in users)
        assert any(u['username'] == 'alice' for u in users)


class TestUserManagerUpdateUser:
    def test_update_username(self, isolated_user_manager):
        manager = isolated_user_manager
        user = manager.create_user('alice', 'pass', auth.ROLE_USER)
        updated = manager.update_user(user.user_id, username='alicia')
        assert updated.username == 'alicia'

    def test_update_password(self, isolated_user_manager):
        manager = isolated_user_manager
        user = manager.create_user('alice', 'old-pass', auth.ROLE_USER)
        manager.update_user(user.user_id, password='new-pass')
        updated = manager.get_user_by_id(user.user_id)
        assert updated.check_password('new-pass')

    def test_update_role(self, isolated_user_manager):
        manager = isolated_user_manager
        user = manager.create_user('alice', 'pass', auth.ROLE_USER)
        manager.update_user(user.user_id, role=auth.ROLE_ADMIN)
        updated = manager.get_user_by_id(user.user_id)
        assert updated.role == auth.ROLE_ADMIN

    def test_update_nonexistent_user_raises(self, isolated_user_manager):
        with pytest.raises(ValueError, match='not found'):
            isolated_user_manager.update_user('no-such-id', username='x')

    def test_update_duplicate_username_raises(self, isolated_user_manager):
        manager = isolated_user_manager
        alice = manager.create_user('alice', 'pass', auth.ROLE_USER)
        manager.create_user('bob', 'pass', auth.ROLE_USER)
        with pytest.raises(ValueError, match='already taken'):
            manager.update_user(alice.user_id, username='bob')

    def test_update_username_same_as_current_no_conflict(self, isolated_user_manager):
        manager = isolated_user_manager
        user = manager.create_user('alice', 'pass', auth.ROLE_USER)
        # Updating to the same username should not raise
        updated = manager.update_user(user.user_id, username='alice')
        assert updated.username == 'alice'

    def test_update_invalid_role_raises(self, isolated_user_manager):
        manager = isolated_user_manager
        user = manager.create_user('alice', 'pass', auth.ROLE_USER)
        with pytest.raises(ValueError, match='Invalid role'):
            manager.update_user(user.user_id, role='superuser')


class TestUserManagerChangePassword:
    def test_change_own_password_user_not_found(self, isolated_user_manager):
        with pytest.raises(ValueError, match='User not found'):
            isolated_user_manager.change_own_password('no-such-id', 'old', 'new')

    def test_change_own_password_too_short(self, isolated_user_manager):
        manager = isolated_user_manager
        user = manager.create_user('alice', 'old-secret', auth.ROLE_USER)
        with pytest.raises(ValueError, match='at least 6 characters'):
            manager.change_own_password(user.user_id, 'old-secret', '12345')

    def test_change_own_password_same_as_current(self, isolated_user_manager):
        manager = isolated_user_manager
        user = manager.create_user('alice', 'old-secret', auth.ROLE_USER)
        with pytest.raises(ValueError, match='different from current'):
            manager.change_own_password(user.user_id, 'old-secret', 'old-secret')


class TestUserManagerAuthenticate:
    def test_authenticate_correct_credentials(self, isolated_user_manager):
        manager = isolated_user_manager
        manager.create_user('alice', 'mypassword', auth.ROLE_USER)
        user = manager.authenticate('alice', 'mypassword')
        assert user is not None
        assert user.username == 'alice'
        assert user.last_login is not None

    def test_authenticate_wrong_password(self, isolated_user_manager):
        manager = isolated_user_manager
        manager.create_user('alice', 'mypassword', auth.ROLE_USER)
        user = manager.authenticate('alice', 'wrongpassword')
        assert user is None

    def test_authenticate_unknown_user(self, isolated_user_manager):
        user = isolated_user_manager.authenticate('nobody', 'pass')
        assert user is None

    @pytest.mark.parametrize('username', ['alice', 'nobody'])
    def test_a_refusal_costs_one_password_check_whether_the_account_exists_or_not(
        self, isolated_user_manager, monkeypatch, username
    ):
        isolated_user_manager.create_user('alice', 'mypassword', auth.ROLE_USER)
        checked = []

        def counting_check(password_hash, password):
            checked.append(password_hash.split('$')[0])
            return check_password_hash(password_hash, password)

        monkeypatch.setattr(auth, 'check_password_hash', counting_check)
        assert isolated_user_manager.authenticate(username, 'wrong') is None
        # The same method and cost as a password stored today
        assert checked == [generate_password_hash('any').split('$')[0]]

    def test_authenticate_updates_last_login(self, isolated_user_manager):
        manager = isolated_user_manager
        manager.create_user('alice', 'mypassword', auth.ROLE_USER)
        user = manager.authenticate('alice', 'mypassword')
        assert user.last_login is not None


class TestUserManagerDeleteUser:
    def test_delete_nonexistent_user_raises(self, isolated_user_manager):
        with pytest.raises(ValueError, match='not found'):
            isolated_user_manager.delete_user('no-such-id')

    def test_delete_user_removes_from_list(self, isolated_user_manager):
        manager = isolated_user_manager
        admin = manager.get_user_by_username(auth.DEFAULT_ADMIN_USERNAME)
        alice = manager.create_user('alice', 'pass', auth.ROLE_USER)
        manager.delete_user(alice.user_id, current_user_id=admin.user_id)
        assert manager.get_user_by_id(alice.user_id) is None

    def test_delete_user_cleans_astrodex(self, isolated_user_manager, tmp_path, monkeypatch):
        manager = isolated_user_manager
        admin = manager.get_user_by_username(auth.DEFAULT_ADMIN_USERNAME)
        alice = manager.create_user('alice', 'pass', auth.ROLE_USER)
        user_id = alice.user_id

        # Create fake astrodex dir structure
        astrodex_dir = tmp_path / 'astrodex'
        images_dir = tmp_path / 'astrodex_images'
        astrodex_dir.mkdir()
        images_dir.mkdir()

        # Create astrodex file with picture reference
        astrodex_data = {
            'items': [
                {
                    'name': 'M42',
                    'pictures': [{'filename': f'{user_id}_test.jpg'}],
                }
            ]
        }
        documents.put_document(user_id, 'astrodex', astrodex_data)

        # Create the image file
        img_file = images_dir / f'{user_id}_test.jpg'
        img_file.write_bytes(b'fake image data')

        # Monkeypatch the directories
        monkeypatch.setattr('observation.astrodex.ASTRODEX_DIR', str(astrodex_dir))
        monkeypatch.setattr('observation.astrodex.ASTRODEX_IMAGES_DIR', str(images_dir))

        manager.delete_user(user_id, current_user_id=admin.user_id)

        # The astrodex went with the account
        assert documents.get_document(user_id, 'astrodex') is None

    def test_delete_user_handles_astrodex_cleanup_failure_gracefully(self, isolated_user_manager, monkeypatch):
        manager = isolated_user_manager
        admin = manager.get_user_by_username(auth.DEFAULT_ADMIN_USERNAME)
        alice = manager.create_user('alice', 'pass', auth.ROLE_USER)

        # Just ensure delete doesn't raise even if cleanup fails
        manager.delete_user(alice.user_id, current_user_id=admin.user_id)
        assert manager.get_user_by_id(alice.user_id) is None

    def test_delete_user_removes_every_per_user_file(
        self, isolated_user_manager, monkeypatch, tmp_path, enforce_foreign_keys
    ):
        """Right to erasure: every record (astrodex, equipment, sessions, plans, wishlist,
        imaging projects) and every file (pictures, attachments) of the deleted user goes, while another
        user's data stays untouched."""
        from db import collections

        manager = isolated_user_manager
        admin = manager.get_user_by_username(auth.DEFAULT_ADMIN_USERNAME)
        alice = manager.create_user('alice', 'pass', auth.ROLE_USER)
        bob = manager.create_user('bob', 'pass', auth.ROLE_USER)

        dirs = {
            'observation.astrodex.ASTRODEX_DIR': 'astrodex',
            'observation.astrodex.ASTRODEX_IMAGES_DIR': 'astrodex_images',
            'observation.observation_sessions.OBSERVATION_SESSIONS_DIR': 'observation_sessions',
        }
        for target, name in dirs.items():
            (tmp_path / name).mkdir()
            monkeypatch.setattr(target, str(tmp_path / name))
        (tmp_path / 'observation_sessions' / 'attachments').mkdir()

        records = {
            'astrodex': {'items': [{'id': 'i', 'name': 'M 31', 'pictures': [{'id': 'p', 'filename': 'x.jpg'}]}]},
            'equipment.telescopes': {'items': [{'id': 't', 'name': 'Scope'}]},
            'equipment.combinations': {'items': [{'id': 'c', 'filter_ids': ['f']}]},
            'observation_sessions': {
                'sessions': [
                    {
                        'id': 's',
                        'nights': [{'id': 'n', 'date': 'd'}],
                        'entries': [
                            {
                                'id': 'e',
                                'night_id': 'n',
                                'filter_breakdown': [
                                    {'id': 'f', 'filter': 'Ha', 'frame_count': 1, 'sub_exposure_seconds': 60}
                                ],
                            }
                        ],
                        'attachments': [{'id': 'a', 'filename': 'f.txt'}],
                    }
                ]
            },
            'wishlist': {'items': [{'id': 'w', 'name': 'M 42'}]},
            'imaging_projects': {
                'projects': [{'id': 'p', 'name': 'M 42', 'filter_goals': [{'filter': 'Ha', 'goal_minutes': 60}]}]
            },
            'fits_mappings': {'equipment': [{'id': 'm', 'telescop': 'S50_1', 'combination_id': 'c'}], 'objects': []},
        }
        for user in (alice, bob):
            for kind, value in records.items():
                documents.put_document(user.user_id, kind, value)
            documents.put_document(user.user_id, 'plan', {'plan': {'entries': [{'id': 'e', 'name': 'M 1'}]}}, 'default')
            (tmp_path / 'astrodex_images' / f'{user.user_id}_picture.jpg').write_bytes(b'jpeg')
            (tmp_path / 'observation_sessions' / 'attachments' / f'{user.user_id}_notes.txt').write_text('n')

        manager.delete_user(alice.user_id, current_user_id=admin.user_id)

        for kind in records:
            assert documents.get_document(alice.user_id, kind) is None, kind
            assert documents.get_document(bob.user_id, kind) is not None, kind
        assert documents.get_document(alice.user_id, 'plan', 'default') is None
        with engine.read() as conn:
            for table in collections.COLLECTION_TABLES:
                owners = set(conn.execute(select(table.c.user_id)).scalars())
                assert alice.user_id not in owners, table.name
                assert bob.user_id in owners, table.name
        assert not list(tmp_path.rglob(f'{alice.user_id}_*'))
        assert len(list(tmp_path.rglob(f'{bob.user_id}_*'))) == 2


class TestUserManagerPreferences:
    def test_get_user_preferences_user_not_found(self, isolated_user_manager):
        with pytest.raises(ValueError, match='User not found'):
            isolated_user_manager.get_user_preferences('no-such-id')

    def test_get_user_preferences_sanitizes_and_saves(self, isolated_user_manager):
        manager = isolated_user_manager
        user = manager.create_user('alice', 'pass', auth.ROLE_USER)
        # Manually corrupt the preferences to trigger sanitization
        user.preferences = {'startup_main_tab': 'skytonight'}  # incomplete prefs
        prefs = manager.get_user_preferences(user.user_id)
        # Should return full sanitized preferences
        assert 'time_format' in prefs

    def test_update_user_preferences_user_not_found(self, isolated_user_manager):
        with pytest.raises(ValueError, match='User not found'):
            isolated_user_manager.update_user_preferences('no-such-id', {'time_format': '24h'})

    @pytest.mark.parametrize(
        'call',
        [
            lambda manager: manager.update_user_profile('no-such-id', {'display_name': 'Vega'}),
            lambda manager: manager.set_user_avatar('no-such-id', 'avatar.webp'),
            lambda manager: manager.reset_user_profile('no-such-id'),
        ],
        ids=['update_profile', 'set_avatar', 'reset_profile'],
    )
    def test_profile_changes_refuse_an_unknown_user(self, isolated_user_manager, call):
        """A profile change for an account that no longer exists raises instead of writing."""
        with pytest.raises(ValueError, match='User not found'):
            call(isolated_user_manager)

    def test_update_user_preferences_not_a_dict(self, isolated_user_manager):
        manager = isolated_user_manager
        user = manager.create_user('alice', 'pass', auth.ROLE_USER)
        with pytest.raises(ValueError, match='must be a dictionary'):
            manager.update_user_preferences(user.user_id, 'not-a-dict')

    def test_update_user_preferences_valid(self, isolated_user_manager):
        manager = isolated_user_manager
        user = manager.create_user('alice', 'pass', auth.ROLE_USER)
        prefs = manager.update_user_preferences(user.user_id, {'theme_mode': 'dark'})
        assert prefs['theme_mode'] == 'dark'


# ===========================================================================
# validate_users_json_data edge cases
# ===========================================================================


class TestValidateUsersJsonData:
    def test_not_a_dict_fails(self):
        is_valid, msg = auth.UserManager.validate_users_json_data([])
        assert not is_valid
        assert 'dictionary' in msg

    def test_empty_dict_valid(self):
        is_valid, msg = auth.UserManager.validate_users_json_data({})
        assert is_valid

    def test_empty_key_fails(self):
        is_valid, msg = auth.UserManager.validate_users_json_data({'': {}})
        assert not is_valid
        assert 'non-empty string' in msg

    def test_user_data_not_dict_fails(self):
        is_valid, msg = auth.UserManager.validate_users_json_data({'uid1': 'not-a-dict'})
        assert not is_valid
        assert 'dictionary' in msg

    def test_missing_required_field_fails(self):
        is_valid, msg = auth.UserManager.validate_users_json_data(
            {
                'uid1': {'user_id': 'uid1', 'username': 'alice', 'role': auth.ROLE_USER, 'created_at': '2026-01-01'}
                # missing password_hash
            }
        )
        assert not is_valid
        assert 'missing' in msg

    def test_invalid_role_fails(self):
        is_valid, msg = auth.UserManager.validate_users_json_data(
            {
                'uid1': {
                    'user_id': 'uid1',
                    'username': 'alice',
                    'password_hash': 'h',
                    'role': 'superuser',
                    'created_at': '2026-01-01',
                }
            }
        )
        assert not is_valid
        assert 'invalid role' in msg.lower()

    def test_preferences_not_dict_fails(self):
        is_valid, msg = auth.UserManager.validate_users_json_data(
            {
                'uid1': {
                    'user_id': 'uid1',
                    'username': 'alice',
                    'password_hash': 'h',
                    'role': auth.ROLE_USER,
                    'created_at': '2026-01-01',
                    'preferences': 'not-a-dict',
                }
            }
        )
        assert not is_valid
        assert 'preferences' in msg

    def test_valid_data_passes(self):
        is_valid, msg = auth.UserManager.validate_users_json_data(
            {
                'uid1': {
                    'user_id': 'uid1',
                    'username': 'alice',
                    'password_hash': 'h',
                    'role': auth.ROLE_USER,
                    'created_at': '2026-01-01',
                }
            }
        )
        assert is_valid


class TestValidateUserPreferences:
    def test_not_dict_fails(self):
        is_valid, msg = auth.UserManager.validate_user_preferences('not-a-dict')
        assert not is_valid

    def test_invalid_startup_main_tab_fails(self):
        is_valid, msg = auth.UserManager.validate_user_preferences({'startup_main_tab': 'invalid-tab'})
        assert not is_valid
        assert 'startup_main_tab' in msg

    def test_invalid_startup_subtab_fails(self):
        is_valid, msg = auth.UserManager.validate_user_preferences({'startup_subtab': 'invalid-subtab'})
        assert not is_valid
        assert 'startup_subtab' in msg

    def test_invalid_density_fails(self):
        is_valid, msg = auth.UserManager.validate_user_preferences({'density': 'ultra-compact'})
        assert not is_valid
        assert 'density' in msg

    def test_invalid_theme_mode_fails(self):
        is_valid, msg = auth.UserManager.validate_user_preferences({'theme_mode': 'sepia'})
        assert not is_valid
        assert 'theme_mode' in msg

    def test_invalid_first_day_of_week_fails(self):
        is_valid, msg = auth.UserManager.validate_user_preferences({'first_day_of_week': 'wednesday'})
        assert not is_valid
        assert 'first_day_of_week' in msg

    def test_invalid_language_fails(self):
        is_valid, msg = auth.UserManager.validate_user_preferences({'language': 'xx'})
        assert not is_valid
        assert 'language' in msg

    def test_notifications_not_dict_fails(self):
        is_valid, msg = auth.UserManager.validate_user_preferences({'notifications': 'yes'})
        assert not is_valid
        assert 'notifications' in msg

    def test_notification_lead_minutes_non_numeric_fails(self):
        prefs = {'notifications': {'triggers': {'N1': {'lead_minutes': 'soon'}}}}
        is_valid, msg = auth.UserManager.validate_user_preferences(prefs)
        assert not is_valid
        assert 'lead_minutes' in msg

    def test_notification_lead_minutes_bool_fails(self):
        """bool is an int subclass, so it must be rejected explicitly."""
        prefs = {'notifications': {'triggers': {'N1': {'lead_minutes': True}}}}
        is_valid, msg = auth.UserManager.validate_user_preferences(prefs)
        assert not is_valid
        assert 'lead_minutes' in msg

    def test_notification_lead_minutes_out_of_range_fails(self):
        prefs = {'notifications': {'triggers': {'N1': {'lead_minutes': 20000}}}}
        is_valid, msg = auth.UserManager.validate_user_preferences(prefs)
        assert not is_valid
        assert 'lead_minutes' in msg

    def test_notification_lead_minutes_valid_passes(self):
        prefs = {'notifications': {'triggers': {'N1': {'lead_minutes': 60}}}}
        is_valid, msg = auth.UserManager.validate_user_preferences(prefs)
        assert is_valid

    def test_notification_kp_threshold_non_numeric_fails(self):
        prefs = {'notifications': {'triggers': {'N7': {'kp_threshold': 'high'}}}}
        is_valid, msg = auth.UserManager.validate_user_preferences(prefs)
        assert not is_valid
        assert 'kp_threshold' in msg

    def test_notification_kp_threshold_bool_fails(self):
        prefs = {'notifications': {'triggers': {'N7': {'kp_threshold': False}}}}
        is_valid, msg = auth.UserManager.validate_user_preferences(prefs)
        assert not is_valid
        assert 'kp_threshold' in msg

    def test_notification_kp_threshold_out_of_range_fails(self):
        prefs = {'notifications': {'triggers': {'N7': {'kp_threshold': 15}}}}
        is_valid, msg = auth.UserManager.validate_user_preferences(prefs)
        assert not is_valid
        assert 'kp_threshold' in msg

    def test_notification_kp_threshold_valid_passes(self):
        prefs = {'notifications': {'triggers': {'N7': {'kp_threshold': 5}}}}
        is_valid, msg = auth.UserManager.validate_user_preferences(prefs)
        assert is_valid

    def test_invalid_experience_level_fails(self):
        is_valid, msg = auth.UserManager.validate_user_preferences({'experience_level': 'expert'})
        assert not is_valid
        assert 'experience_level' in msg

    def test_valid_experience_level_passes(self):
        for level in ('beginner', 'intermediate', 'advanced'):
            is_valid, msg = auth.UserManager.validate_user_preferences({'experience_level': level})
            assert is_valid

    def test_beginner_catalog_enabled_not_bool_fails(self):
        is_valid, msg = auth.UserManager.validate_user_preferences({'beginner_catalog_enabled': 'yes'})
        assert not is_valid
        assert 'beginner_catalog_enabled' in msg

    def test_beginner_catalog_enabled_bool_passes(self):
        is_valid, msg = auth.UserManager.validate_user_preferences({'beginner_catalog_enabled': False})
        assert is_valid

    def test_recommendations_enabled_not_bool_fails(self):
        is_valid, msg = auth.UserManager.validate_user_preferences({'recommendations_enabled': 'yes'})
        assert not is_valid
        assert 'recommendations_enabled' in msg

    def test_recommendations_enabled_bool_passes(self):
        is_valid, msg = auth.UserManager.validate_user_preferences({'recommendations_enabled': True})
        assert is_valid

    def test_mqtt_publish_enabled_not_bool_fails(self):
        is_valid, msg = auth.UserManager.validate_user_preferences({'mqtt_publish_enabled': 'yes'})
        assert is_valid is False
        assert 'mqtt_publish_enabled' in msg

    def test_mqtt_publish_enabled_bool_passes_and_defaults_off(self):
        is_valid, _msg = auth.UserManager.validate_user_preferences({'mqtt_publish_enabled': True})
        assert is_valid is True
        assert auth.DEFAULT_USER_PREFERENCES['mqtt_publish_enabled'] is False
        assert auth.UserManager.sanitize_user_preferences({})['mqtt_publish_enabled'] is False
        assert (
            auth.UserManager.sanitize_user_preferences({'mqtt_publish_enabled': True})['mqtt_publish_enabled'] is True
        )

    def test_achievements_preferences_default_on_and_empty(self):
        """Badges are on by default, nothing has been seen yet, no review is dismissed."""
        defaults = auth.UserManager.sanitize_user_preferences({})
        assert defaults['achievements_enabled'] is True
        assert defaults['achievements_seen'] == []
        assert defaults['year_review_dismissed'] is None

    def test_achievements_enabled_not_bool_fails(self):
        is_valid, msg = auth.UserManager.validate_user_preferences({'achievements_enabled': 'no'})
        assert is_valid is False
        assert 'achievements_enabled' in msg

    @pytest.mark.parametrize(
        'value',
        ['first_galaxy', [1, 2], [''], ['x' * 65], ['badge'] * (auth.MAX_ACHIEVEMENTS_SEEN + 1)],
    )
    def test_achievements_seen_rejects_anything_but_a_short_id_list(self, value):
        is_valid, msg = auth.UserManager.validate_user_preferences({'achievements_seen': value})
        assert is_valid is False
        assert 'achievements_seen' in msg

    def test_achievements_seen_list_passes(self):
        is_valid, _msg = auth.UserManager.validate_user_preferences({'achievements_seen': ['first_galaxy']})
        assert is_valid is True

    @pytest.mark.parametrize('value', ['2026', True, 1800, 2300, 2026.0])
    def test_year_review_dismissed_must_be_a_plausible_year(self, value):
        is_valid, msg = auth.UserManager.validate_user_preferences({'year_review_dismissed': value})
        assert is_valid is False
        assert 'year_review_dismissed' in msg

    def test_year_review_dismissed_year_or_none_passes(self):
        assert auth.UserManager.validate_user_preferences({'year_review_dismissed': 2026})[0] is True
        assert auth.UserManager.validate_user_preferences({'year_review_dismissed': None})[0] is True

    def test_wizard_not_dict_fails(self):
        is_valid, msg = auth.UserManager.validate_user_preferences({'wizard': 'yes'})
        assert not is_valid
        assert 'wizard' in msg

    def test_wizard_completed_not_bool_fails(self):
        is_valid, msg = auth.UserManager.validate_user_preferences({'wizard': {'completed': 'yes'}})
        assert not is_valid
        assert 'wizard' in msg

    def test_wizard_skipped_not_bool_fails(self):
        is_valid, msg = auth.UserManager.validate_user_preferences({'wizard': {'skipped': 'yes'}})
        assert not is_valid
        assert 'wizard' in msg

    def test_wizard_valid_passes(self):
        is_valid, msg = auth.UserManager.validate_user_preferences({'wizard': {'completed': True, 'skipped': False}})
        assert is_valid

    def test_valid_minimal_preferences(self):
        is_valid, msg = auth.UserManager.validate_user_preferences({'time_format': '24h'})
        assert is_valid

    def test_valid_full_preferences(self):
        prefs = {
            'startup_main_tab': 'skytonight',
            'startup_subtab': 'astro-weather',
            'time_format': '24h',
            'density': 'compact',
            'theme_mode': 'dark',
            'first_day_of_week': 'sunday',
            'language': 'en',
            'notifications': {'enabled': True},
        }
        is_valid, msg = auth.UserManager.validate_user_preferences(prefs)
        assert is_valid

    def test_unknown_keys_silently_ignored(self):
        is_valid, msg = auth.UserManager.validate_user_preferences({'unknown_future_key': 'value'})
        assert is_valid

    def test_default_experience_level_is_advanced(self):
        """Locks in the resolved feature.md discrepancy: 'advanced', not 'beginner'."""
        assert auth.DEFAULT_USER_PREFERENCES['experience_level'] == 'advanced'

    def test_default_wizard_state_is_not_completed_or_skipped(self):
        assert auth.DEFAULT_USER_PREFERENCES['wizard'] == {'completed': False, 'skipped': False}

    def test_default_notifications_includes_n8_trigger(self):
        assert 'N8' in auth.DEFAULT_USER_PREFERENCES['notifications']['triggers']

    def test_default_notifications_includes_n9_trigger_with_two_day_lead(self):
        """N9 (meteor shower / comet heads-up) has a server-side default matching the browser's: on, 2 days."""
        assert auth.DEFAULT_USER_PREFERENCES['notifications']['triggers']['N9'] == {
            'enabled': True,
            'lead_minutes': 2880,
        }

    def test_default_notifications_keep_the_best_night_alert_off(self):
        """N10 (best night of the week) is opt-in: an existing account gets no new kind of message."""
        assert auth.DEFAULT_USER_PREFERENCES['notifications']['triggers']['N10'] == {'enabled': False}

    def test_default_notifications_keep_the_remarkable_event_alert_off(self):
        """N11 (close conjunction, occultation, Lunar X) is opt-in too, twelve hours ahead."""
        assert auth.DEFAULT_USER_PREFERENCES['notifications']['triggers']['N11'] == {
            'enabled': False,
            'lead_minutes': 720,
        }

    def test_default_notifications_keep_the_new_object_alert_off(self):
        """N12 (new supernova or nova) is opt-in too, for the bright ones."""
        assert auth.DEFAULT_USER_PREFERENCES['notifications']['triggers']['N12'] == {
            'enabled': False,
            'magnitude_limit': 13,
        }

    @pytest.mark.parametrize(('limit', 'valid'), [(8, True), (16, True), (7, False), (17, False), ('13', False)])
    def test_notification_magnitude_limit(self, limit, valid):
        """Only a magnitude the page offers, or close to it, is stored."""
        prefs = {'notifications': {'triggers': {'N12': {'magnitude_limit': limit}}}}
        ok, message = auth.UserManager.validate_user_preferences(prefs)
        assert ok is valid, message


def _saved_view(**overrides):
    """A valid saved DSO filter view, as the SkyTonight filter bar stores it."""
    view = {
        'id': 'v-abc123-x1y2',
        'name': 'Small galaxies, Seestar',
        'filters': {
            'filterRaw': 'galaxy',
            'fotoEnabled': True,
            'fotoThreshold': 0.6,
            'constellation': 'UMa',
            'typeVal': '',
            'catalogueVal': 'Messier',
            'difficultyVal': '',
            'sizeMin': '',
            'sizeMax': '20',
            'sbMax': '13.5',
            'altMin': '30',
            'altStart': '22',
            'altEnd': '2',
            'maxIntegration': '',
            'combinationId': '0b6f2c1e-5b1c-4c8e-9a40-2d0f1b9c7e11',
            'fovFit': True,
        },
    }
    view.update(overrides)
    return view


class TestDsoSavedViews:
    def test_default_is_an_empty_list(self):
        """A user starts with no saved filter view, and the default is never shared by reference."""
        first = auth.UserManager.sanitize_user_preferences({})
        first['dso_saved_views'].append(_saved_view())
        assert auth.UserManager.sanitize_user_preferences({})['dso_saved_views'] == []

    def test_valid_views_pass(self):
        """Full views, an empty filters object and an empty list are all accepted."""
        views = [_saved_view(), _saved_view(id='v-2', name='Empty', filters={})]
        assert auth.UserManager.validate_user_preferences({'dso_saved_views': views}) == (True, '')
        assert auth.UserManager.validate_user_preferences({'dso_saved_views': []})[0] is True

    @pytest.mark.parametrize(
        'views',
        [
            'not-a-list',
            [_saved_view()] * 2,
            [_saved_view(id='V-UPPER')],
            [_saved_view(id='x' * 41)],
            [_saved_view(name='   ')],
            [_saved_view(name='n' * (auth.MAX_DSO_VIEW_NAME_LENGTH + 1))],
            [_saved_view(filters='all')],
            [{**_saved_view(), 'extra': 1}],
            ['view'],
            [_saved_view(id=f'v-{index}') for index in range(auth.MAX_DSO_SAVED_VIEWS + 1)],
        ],
        ids=[
            'not-list',
            'duplicate-id',
            'bad-id-chars',
            'id-too-long',
            'blank-name',
            'name-too-long',
            'filters-not-dict',
            'unknown-view-key',
            'view-not-dict',
            'too-many',
        ],
    )
    def test_malformed_views_fail(self, views):
        """A wrong shape, id, name or count is refused with the preference named."""
        is_valid, msg = auth.UserManager.validate_user_preferences({'dso_saved_views': views})
        assert is_valid is False
        assert 'dso_saved_views' in msg

    @pytest.mark.parametrize(
        ('key', 'value'),
        [
            ('filterRaw', 'x' * 101),
            ('filterRaw', 3),
            ('constellation', None),
            ('sizeMax', 'twenty'),
            ('sizeMax', 20),
            ('altMin', 'nan'),
            ('sbMax', 'inf'),
            ('maxIntegration', '1' * 17),
            ('fovFit', 'yes'),
            ('fotoThreshold', 1.5),
            ('fotoThreshold', True),
            ('scriptInjection', ''),
        ],
    )
    def test_bad_filter_values_fail(self, key, value):
        """Each filter keeps the type and bounds of its input; unknown filters are refused."""
        view = _saved_view()
        view['filters'][key] = value
        is_valid, msg = auth.UserManager.validate_user_preferences({'dso_saved_views': [view]})
        assert is_valid is False
        assert key in msg

    def test_saved_views_round_trip_and_reach_the_export(self, isolated_user_manager):
        """Saved views persist on the account, leave other preferences alone, and are exported."""
        manager = isolated_user_manager
        user = manager.create_user('views_user', 'password123', auth.ROLE_USER)
        manager.update_user_preferences(user.user_id, {'theme_mode': 'dark'})

        prefs = manager.update_user_preferences(user.user_id, {'dso_saved_views': [_saved_view()]})

        assert prefs['dso_saved_views'] == [_saved_view()]
        assert prefs['theme_mode'] == 'dark'
        stored = manager.get_user_by_id(user.user_id)
        assert stored is not None
        account = user_data._account_record(stored)
        assert account['preferences']['dso_saved_views'][0]['name'] == 'Small galaxies, Seestar'

    def test_invalid_saved_views_are_not_stored(self, isolated_user_manager):
        """A refused payload raises and leaves the previous views in place."""
        manager = isolated_user_manager
        user = manager.create_user('views_user2', 'password123', auth.ROLE_USER)
        manager.update_user_preferences(user.user_id, {'dso_saved_views': [_saved_view()]})

        with pytest.raises(ValueError, match='dso_saved_views'):
            manager.update_user_preferences(user.user_id, {'dso_saved_views': [_saved_view(name='')]})

        stored = manager.get_user_by_id(user.user_id)
        assert stored is not None
        assert stored.preferences['dso_saved_views'] == [_saved_view()]


class TestSanitizeUserPreferences:
    def test_none_input_returns_defaults(self):
        result = auth.UserManager.sanitize_user_preferences(None)
        assert result == auth.DEFAULT_USER_PREFERENCES

    def test_not_dict_returns_defaults(self):
        result = auth.UserManager.sanitize_user_preferences('string')
        assert result == auth.DEFAULT_USER_PREFERENCES

    def test_partial_prefs_merged_with_defaults(self):
        result = auth.UserManager.sanitize_user_preferences({'startup_main_tab': 'skytonight'})
        assert result['startup_main_tab'] == 'skytonight'
        assert result['time_format'] == auth.DEFAULT_USER_PREFERENCES['time_format']

    def test_unknown_keys_not_included(self):
        result = auth.UserManager.sanitize_user_preferences({'unknown_key': 'value'})
        assert 'unknown_key' not in result


# ===========================================================================
# Auth decorators (via Flask app)
# ===========================================================================


class TestAuthDecorators:
    @pytest.fixture
    def flask_app(self, tmp_path, monkeypatch):
        """Set up a minimal Flask app with auth routes for testing."""
        from app import app as flask_app

        flask_app.config['TESTING'] = True

        # Reset user manager state onto this test's database
        auth.user_manager.invalidate_cache()
        auth.user_manager.load_users()

        return flask_app

    def test_login_required_blocks_unauthenticated(self, flask_app):
        with flask_app.test_client() as c:
            resp = c.get('/api/skytonight/scheduler/status')
            assert resp.status_code == 401

    def test_admin_required_blocks_regular_user(self, flask_app):
        with flask_app.test_client() as c:
            user = auth.user_manager.create_user('reguser', 'pass', auth.ROLE_USER)
            with c.session_transaction() as sess:
                fill_session(sess, user)
            resp = c.post('/api/skytonight/scheduler/trigger')
            assert resp.status_code == 403

    def test_admin_required_allows_admin(self, flask_app, monkeypatch):
        from blueprints import skytonight_api as _mod

        monkeypatch.setattr(_mod, 'get_skytonight_scheduler_for_api', lambda: None)
        with flask_app.test_client() as c:
            admin = auth.user_manager.get_user_by_username(auth.DEFAULT_ADMIN_USERNAME)
            with c.session_transaction() as sess:
                fill_session(sess, admin)
            resp = c.post('/api/skytonight/scheduler/trigger')
            # Should not be 401 or 403
            assert resp.status_code in (200, 500)

    def test_admin_required_refuses_a_session_without_account(self, flask_app):
        """A session whose account no longer exists is not a permission problem: it is refused."""
        with flask_app.test_client() as c:
            with c.session_transaction() as sess:
                fill_session(sess, MISSING_ACCOUNT)
            resp = c.post('/api/skytonight/scheduler/trigger')
            assert resp.status_code == 401
            assert 'Set-Cookie' not in resp.headers

    def test_login_required_refuses_a_session_without_account(self, flask_app):
        """An account deleted (or replaced by a restore) after sign-in: 401, and the pages clear the cookie."""
        with flask_app.test_client() as c:
            with c.session_transaction() as sess:
                fill_session(sess, MISSING_ACCOUNT)
            resp = c.get('/api/config')
            assert resp.status_code == 401
            assert resp.get_json() == {'error': 'Authentication required'}
            assert 'Set-Cookie' not in resp.headers

    def test_get_current_user_returns_none_when_no_session(self, flask_app):
        with flask_app.test_request_context('/'):
            user = auth.get_current_user()
            assert user is None

    def test_get_current_user_returns_user_when_session_set(self, flask_app):
        with flask_app.test_request_context('/'):
            from flask import session

            fill_session(session, auth.user_manager.get_user_by_username(auth.DEFAULT_ADMIN_USERNAME))
            user = auth.get_current_user()
            assert user is not None
            assert user.username == auth.DEFAULT_ADMIN_USERNAME


# ===========================================================================
# auth.UserManager.save_users failure path
# ===========================================================================


class TestSaveUsersFailurePaths:
    def test_save_users_rejects_invalid_data_and_keeps_database(self, isolated_user_manager):
        from db import users_store

        alice = isolated_user_manager.create_user('alice', 'pass', auth.ROLE_USER)
        isolated_user_manager.users[alice.user_id].role = 'emperor'

        with pytest.raises(ValueError):
            isolated_user_manager.save_users()
        assert users_store.get_user(alice.user_id)['role'] == auth.ROLE_USER

    def test_database_error_rolls_back_the_whole_write(self, isolated_user_manager, monkeypatch):
        """A failure inside a multi-step write leaves the table as it was."""
        from db import users_store

        def _fail(_users):
            raise OSError('disk full')

        monkeypatch.setattr(users_store, 'upsert_users', _fail)
        with pytest.raises(OSError):
            isolated_user_manager.create_user('alice', 'pass', auth.ROLE_USER)
        assert all(u['username'] != 'alice' for u in users_store.get_all_users().values())

    def test_ensure_default_admin_does_not_duplicate(self, isolated_user_manager):
        manager = isolated_user_manager
        # Call ensure_default_admin again; should not create a duplicate
        manager.ensure_default_admin()
        admins = [u for u in manager.users.values() if u.username == auth.DEFAULT_ADMIN_USERNAME]
        assert len(admins) == 1


# ===========================================================================
# Additional coverage for missing lines
# ===========================================================================


class TestDeleteUserAstrodexCleanup:
    """Target astrodex file exists, images, listdir cleanup."""

    def test_delete_user_with_astrodex_file_and_images(self, isolated_user_manager, tmp_path, monkeypatch):
        """Covers full astrodex cleanup."""
        manager = isolated_user_manager
        admin = manager.get_user_by_username(auth.DEFAULT_ADMIN_USERNAME)
        alice = manager.create_user('alice', 'pass', auth.ROLE_USER)
        user_id = alice.user_id

        # Create fake astrodex dir structure
        astrodex_dir = tmp_path / 'astrodex'
        images_dir = tmp_path / 'astrodex_images'
        astrodex_dir.mkdir()
        images_dir.mkdir()

        # Create astrodex file with picture references
        valid_filename = f'{user_id}_pic1.jpg'
        traversal_filename = '../outside.jpg'  # should be ignored (path traversal)
        astrodex_data = {
            'items': [
                {
                    'name': 'M42',
                    'pictures': [
                        {'filename': valid_filename},
                        {'filename': traversal_filename},  # invalid chars → skipped
                    ],
                }
            ]
        }
        documents.put_document(user_id, 'astrodex', astrodex_data)

        # Create the image files
        img_file = images_dir / valid_filename
        img_file.write_bytes(b'fake image data')

        # Create another image with user_id prefix (for listdir loop)
        img_file2 = images_dir / f'{user_id}_pic2.jpg'
        img_file2.write_bytes(b'another image')

        monkeypatch.setattr('observation.astrodex.ASTRODEX_DIR', str(astrodex_dir))
        monkeypatch.setattr('observation.astrodex.ASTRODEX_IMAGES_DIR', str(images_dir))

        manager.delete_user(user_id, current_user_id=admin.user_id)

        # The astrodex went with the account
        assert documents.get_document(user_id, 'astrodex') is None
        # Image files should be deleted
        assert not img_file.exists()
        assert not img_file2.exists()

    def test_delete_user_keeps_the_picture_files_of_other_users(self, isolated_user_manager, tmp_path, monkeypatch):
        """Records that name another member's file do not take that file with the account; an
        older picture without an account prefix still goes with the only account that records it."""
        manager = isolated_user_manager
        admin = manager.get_user_by_username(auth.DEFAULT_ADMIN_USERNAME)
        alice = manager.create_user('alice', 'pass', auth.ROLE_USER)
        bob = manager.create_user('bob', 'pass', auth.ROLE_USER)
        monkeypatch.setattr('observation.astrodex.ASTRODEX_IMAGES_DIR', str(tmp_path))

        names = {'bob': f'{bob.user_id}_m31.jpg', 'bob_older': 'bob_m31.jpg', 'alice_older': 'alice_m42.jpg'}
        for name in names.values():
            (tmp_path / name).write_bytes(b'jpeg')
        pictures = [{'id': name, 'filename': filename} for name, filename in names.items()]
        documents.put_document(
            alice.user_id, 'astrodex', {'items': [{'id': 'a', 'name': 'M 31', 'pictures': pictures}]}
        )
        documents.put_document(
            bob.user_id, 'astrodex', {'items': [{'id': 'b', 'name': 'M 31', 'pictures': pictures[:2]}]}
        )

        manager.delete_user(alice.user_id, current_user_id=admin.user_id)

        assert (tmp_path / names['bob']).exists()
        assert (tmp_path / names['bob_older']).exists()
        assert not (tmp_path / names['alice_older']).exists()

    def test_delete_user_astrodex_read_error_logged(self, isolated_user_manager, tmp_path, monkeypatch):
        """An Astrodex that cannot be read does not block the account deletion (no picture to remove)."""
        manager = isolated_user_manager
        admin = manager.get_user_by_username(auth.DEFAULT_ADMIN_USERNAME)
        alice = manager.create_user('alice', 'pass', auth.ROLE_USER)
        user_id = alice.user_id

        images_dir = tmp_path / 'astrodex_images'
        images_dir.mkdir()
        monkeypatch.setattr('observation.astrodex.ASTRODEX_IMAGES_DIR', str(images_dir))

        def failing_load(_user_id):
            raise OSError('database locked')

        monkeypatch.setattr('observation.astrodex.load_user_astrodex', failing_load)

        manager.delete_user(user_id, current_user_id=admin.user_id)
        assert manager.get_user_by_id(user_id) is None

    def test_delete_user_image_remove_failure_logged(self, isolated_user_manager, tmp_path, monkeypatch):
        """Covers os.remove fails for image → warning logged."""
        manager = isolated_user_manager
        admin = manager.get_user_by_username(auth.DEFAULT_ADMIN_USERNAME)
        alice = manager.create_user('alice', 'pass', auth.ROLE_USER)
        user_id = alice.user_id

        astrodex_dir = tmp_path / 'astrodex'
        images_dir = tmp_path / 'astrodex_images'
        astrodex_dir.mkdir()
        images_dir.mkdir()

        valid_filename = f'{user_id}_pic1.jpg'
        astrodex_data = {'items': [{'name': 'M42', 'pictures': [{'filename': valid_filename}]}]}
        documents.put_document(user_id, 'astrodex', astrodex_data)

        img_file = images_dir / valid_filename
        img_file.write_bytes(b'data')

        monkeypatch.setattr('observation.astrodex.ASTRODEX_DIR', str(astrodex_dir))
        monkeypatch.setattr('observation.astrodex.ASTRODEX_IMAGES_DIR', str(images_dir))

        original_remove = os.remove
        call_count = [0]

        def failing_remove(path):
            call_count[0] += 1
            if str(valid_filename) in str(path) and call_count[0] <= 2:
                raise OSError('Permission denied')
            original_remove(path)

        monkeypatch.setattr(os, 'remove', failing_remove)

        # Should not raise - failure should be silently logged
        manager.delete_user(user_id, current_user_id=admin.user_id)


class TestUserRequiredDecorator:
    """Covers user_required decorator - tested directly via decorator logic."""

    def test_user_required_blocks_unauthenticated(self, isolated_user_manager):
        """Test decorator logic by calling the inner decorated_function directly."""
        from flask import Flask

        mini_app = Flask(__name__ + '_user_req')
        mini_app.config['TESTING'] = True
        mini_app.config['SECRET_KEY'] = 'test-secret'

        @mini_app.route('/protected')
        @auth.user_required
        def protected():
            from flask import jsonify

            return jsonify({'ok': True})

        with mini_app.test_client() as c:
            resp = c.get('/protected')
            assert resp.status_code == 401

    def test_user_required_blocks_read_only_user(self, isolated_user_manager):
        from flask import Flask

        mini_app = Flask(__name__ + '_user_req_ro')
        mini_app.config['TESTING'] = True
        mini_app.config['SECRET_KEY'] = 'test-secret'

        @mini_app.route('/protected')
        @auth.user_required
        def protected():
            from flask import jsonify

            return jsonify({'ok': True})

        isolated_user_manager.create_user('viewer', 'pass', auth.ROLE_READ_ONLY)
        with mini_app.test_client() as c:
            with c.session_transaction() as sess:
                fill_session(sess, auth.user_manager.get_user_by_username('viewer'))
            resp = c.get('/protected')
            assert resp.status_code == 403

    def test_user_required_blocks_unknown_user_in_session(self, isolated_user_manager):
        from flask import Flask

        mini_app = Flask(__name__ + '_user_req_ghost')
        mini_app.config['TESTING'] = True
        mini_app.config['SECRET_KEY'] = 'test-secret'

        @mini_app.route('/protected')
        @auth.user_required
        def protected():
            from flask import jsonify

            return jsonify({'ok': True})

        with mini_app.test_client() as c:
            with c.session_transaction() as sess:
                fill_session(sess, MISSING_ACCOUNT)
            resp = c.get('/protected')
            assert resp.status_code == 401
            assert 'Set-Cookie' not in resp.headers

    def test_user_required_allows_regular_user(self, isolated_user_manager):
        from flask import Flask

        mini_app = Flask(__name__ + '_user_req_regular')
        mini_app.config['TESTING'] = True
        mini_app.config['SECRET_KEY'] = 'test-secret'

        @mini_app.route('/protected')
        @auth.user_required
        def protected():
            from flask import jsonify

            return jsonify({'ok': True})

        isolated_user_manager.create_user('regular', 'pass', auth.ROLE_USER)
        with mini_app.test_client() as c:
            with c.session_transaction() as sess:
                fill_session(sess, auth.user_manager.get_user_by_username('regular'))
            resp = c.get('/protected')
            assert resp.status_code == 200

    def test_user_required_allows_admin(self, isolated_user_manager):
        from flask import Flask

        mini_app = Flask(__name__ + '_user_req_admin')
        mini_app.config['TESTING'] = True
        mini_app.config['SECRET_KEY'] = 'test-secret'

        @mini_app.route('/protected')
        @auth.user_required
        def protected():
            from flask import jsonify

            return jsonify({'ok': True})

        with mini_app.test_client() as c:
            with c.session_transaction() as sess:
                fill_session(sess, auth.user_manager.get_user_by_username(auth.DEFAULT_ADMIN_USERNAME))
            resp = c.get('/protected')
            assert resp.status_code == 200


class TestGetUserPreferencesSaveOnSanitize:
    """Covers save_users called when sanitized prefs differ."""

    def test_get_user_preferences_saves_when_sanitized(self, isolated_user_manager):
        manager = isolated_user_manager
        user = manager.create_user('alice', 'pass', auth.ROLE_USER)

        # Manually set preferences to a subset (dirty) state
        user.preferences = {'startup_main_tab': 'skytonight'}  # missing many keys

        # get_user_preferences should sanitize and save
        prefs = manager.get_user_preferences(user.user_id)

        # All default keys should now be present
        assert 'time_format' in prefs
        assert 'density' in prefs

        # And the updated user should have the sanitized preferences saved
        reloaded = manager.get_user_by_id(user.user_id)
        assert 'time_format' in reloaded.preferences


class TestValidateUsersJsonDataPreferencesInvalid:
    """Covers invalid preferences inside validate_users_json_data."""

    def test_invalid_preferences_in_user_data_fails(self):
        data = {
            'uid1': {
                'user_id': 'uid1',
                'username': 'alice',
                'password_hash': 'h',
                'role': auth.ROLE_USER,
                'created_at': '2026-01-01',
                'preferences': {'time_format': 'invalid-format'},  # invalid value
            }
        }
        is_valid, msg = auth.UserManager.validate_users_json_data(data)
        assert not is_valid
        assert 'preferences' in msg.lower() or 'time_format' in msg.lower()


class TestLoginRequiredDecoratorPassThrough:
    """Covers login_required passes through to the wrapped function."""

    def test_login_required_passes_through_authenticated(self, isolated_user_manager):
        from flask import Flask

        mini_app = Flask(__name__ + '_login_req')
        mini_app.config['TESTING'] = True
        mini_app.config['SECRET_KEY'] = 'test-secret'

        @mini_app.route('/guarded')
        @auth.login_required
        def guarded():
            from flask import jsonify

            return jsonify({'reached': True})

        with mini_app.test_client() as c:
            with c.session_transaction() as sess:
                fill_session(sess, auth.user_manager.get_user_by_username(auth.DEFAULT_ADMIN_USERNAME))
            resp = c.get('/guarded')
            assert resp.status_code == 200
            assert resp.get_json()['reached'] is True


class TestAdminRequiredDecoratorUnauthenticated:
    """Covers admin_required blocks unauthenticated requests."""

    def test_admin_required_blocks_no_session(self, isolated_user_manager):
        from flask import Flask

        mini_app = Flask(__name__ + '_admin_req')
        mini_app.config['TESTING'] = True
        mini_app.config['SECRET_KEY'] = 'test-secret'

        @mini_app.route('/admin-only', methods=['POST'])
        @auth.admin_required
        def admin_only():
            from flask import jsonify

            return jsonify({'ok': True})

        with mini_app.test_client() as c:
            resp = c.post('/admin-only')
            assert resp.status_code == 401

    def test_admin_required_blocks_regular_user(self, isolated_user_manager):
        from flask import Flask

        mini_app = Flask(__name__ + '_admin_req_block')
        mini_app.config['TESTING'] = True
        mini_app.config['SECRET_KEY'] = 'test-secret'

        @mini_app.route('/admin-only', methods=['POST'])
        @auth.admin_required
        def admin_only():
            from flask import jsonify

            return jsonify({'ok': True})

        isolated_user_manager.create_user('reguser', 'pass', auth.ROLE_USER)
        with mini_app.test_client() as c:
            with c.session_transaction() as sess:
                fill_session(sess, auth.user_manager.get_user_by_username('reguser'))
            resp = c.post('/admin-only')
            assert resp.status_code == 403

    def test_admin_required_allows_admin(self, isolated_user_manager):
        from flask import Flask

        mini_app = Flask(__name__ + '_admin_req_allow')
        mini_app.config['TESTING'] = True
        mini_app.config['SECRET_KEY'] = 'test-secret'

        @mini_app.route('/admin-only', methods=['POST'])
        @auth.admin_required
        def admin_only():
            from flask import jsonify

            return jsonify({'ok': True})

        with mini_app.test_client() as c:
            with c.session_transaction() as sess:
                fill_session(sess, auth.user_manager.get_user_by_username(auth.DEFAULT_ADMIN_USERNAME))
            resp = c.post('/admin-only')
            assert resp.status_code == 200


class TestUpdateUserPreferencesMergedValidation:
    """Covers update_user_preferences merged validation failure."""

    def test_update_preferences_merged_validation_fails(self, isolated_user_manager, monkeypatch):
        """Covers the case where merged preferences fail validation."""
        manager = isolated_user_manager
        user = manager.create_user('alice', 'pass', auth.ROLE_USER)

        call_count = [0]
        original_validate = auth.UserManager.validate_user_preferences

        def patched_validate(prefs):
            call_count[0] += 1
            # First call (individual validation) passes, second call (merged) fails
            if call_count[0] > 1:
                return False, 'merged validation failed'
            return original_validate(prefs)

        monkeypatch.setattr(auth.UserManager, 'validate_user_preferences', staticmethod(patched_validate))

        with pytest.raises(ValueError, match='merged validation failed'):
            manager.update_user_preferences(user.user_id, {'theme_mode': 'dark'})


class TestDeleteUserImageTraversalGuard:
    """Covers file_path doesn't start with base_images_dir → continue."""

    def test_delete_user_image_traversal_skipped(self, isolated_user_manager, tmp_path, monkeypatch):
        """Test that images with paths outside images_dir are skipped."""
        manager = isolated_user_manager
        admin = manager.get_user_by_username(auth.DEFAULT_ADMIN_USERNAME)
        alice = manager.create_user('alice', 'pass', auth.ROLE_USER)
        user_id = alice.user_id

        astrodex_dir = tmp_path / 'astrodex'
        images_dir = tmp_path / 'astrodex_images'
        astrodex_dir.mkdir()
        images_dir.mkdir()

        # Create astrodex file with a picture filename
        valid_filename = f'{user_id}_pic1.jpg'
        astrodex_data = {'items': [{'name': 'M42', 'pictures': [{'filename': valid_filename}]}]}
        documents.put_document(user_id, 'astrodex', astrodex_data)

        monkeypatch.setattr('observation.astrodex.ASTRODEX_DIR', str(astrodex_dir))
        monkeypatch.setattr('observation.astrodex.ASTRODEX_IMAGES_DIR', str(images_dir))

        # Make normpath return a path outside images_dir for the image file
        original_normpath = os.path.normpath

        def patched_normpath(path):
            if valid_filename in str(path) and 'astrodex_images' in str(path):
                # Return a traversal path outside images_dir
                return str(tmp_path / 'outside_dir' / valid_filename)
            return original_normpath(path)

        monkeypatch.setattr(os.path, 'normpath', patched_normpath)

        # Should complete without error - traversal paths are skipped
        manager.delete_user(user_id, current_user_id=admin.user_id)
        assert manager.get_user_by_id(user_id) is None


class TestDeleteUserListdirRemoveFails:
    """os.remove raises in the listdir loop."""

    def test_delete_user_listdir_remove_fails(self, isolated_user_manager, tmp_path, monkeypatch):
        """os.remove on a listdir-found image raises → warning logged."""
        manager = isolated_user_manager
        admin = manager.get_user_by_username(auth.DEFAULT_ADMIN_USERNAME)
        alice = manager.create_user('alice', 'pass', auth.ROLE_USER)
        user_id = alice.user_id

        astrodex_dir = tmp_path / 'astrodex'
        images_dir = tmp_path / 'astrodex_images'
        astrodex_dir.mkdir()
        images_dir.mkdir()

        # No astrodex JSON → image_filenames is empty, first loop is no-op
        # Create an image matching the user_id prefix for the listdir loop
        img_filename = f'{user_id}_pic.jpg'
        img_file = images_dir / img_filename
        img_file.write_bytes(b'data')

        monkeypatch.setattr('observation.astrodex.ASTRODEX_DIR', str(astrodex_dir))
        monkeypatch.setattr('observation.astrodex.ASTRODEX_IMAGES_DIR', str(images_dir))

        original_remove = os.remove

        def _fail_remove(path):
            if img_filename in str(path):
                raise OSError('cannot remove')
            original_remove(path)

        monkeypatch.setattr(os, 'remove', _fail_remove)
        manager.delete_user(user_id, current_user_id=admin.user_id)
        assert manager.get_user_by_id(user_id) is None


# ---------------------------------------------------------------------------
# Merged from former test_coverage_paths3.py
# ---------------------------------------------------------------------------


class TestAuthDeleteUserMissingBranches:
    """Cover delete_user image-cleanup branches not yet hit."""

    @pytest.fixture
    def setup_auth_manager(self, tmp_path, monkeypatch):
        from utils import auth

        manager = auth.UserManager()
        admin = manager.get_user_by_username(auth.DEFAULT_ADMIN_USERNAME)
        alice = manager.create_user("alice_cov3", "pass", auth.ROLE_USER)

        astrodex_dir = tmp_path / "astrodex"
        images_dir = tmp_path / "astrodex_images"
        astrodex_dir.mkdir()
        images_dir.mkdir()

        monkeypatch.setattr("observation.astrodex.ASTRODEX_DIR", str(astrodex_dir))
        monkeypatch.setattr("observation.astrodex.ASTRODEX_IMAGES_DIR", str(images_dir))

        return manager, admin, alice, astrodex_dir, images_dir

    def test_image_file_referenced_but_missing(self, tmp_path, monkeypatch, setup_auth_manager):
        """image listed in astrodex but doesn't exist on disk → skip."""
        manager, admin, alice, astrodex_dir, images_dir = setup_auth_manager
        user_id = alice.user_id

        # Astrodex references an image that does NOT exist on disk
        astrodex_data = {"items": [{"name": "M42", "pictures": [{"filename": f"{user_id}_missing.jpg"}]}]}
        documents.put_document(user_id, 'astrodex', astrodex_data)

        # No actual image file → os.path.exists(file_path) is False
        manager.delete_user(user_id, current_user_id=admin.user_id)
        assert manager.get_user_by_id(user_id) is None

    def test_listdir_filename_not_matching_user_prefix(self, tmp_path, monkeypatch, setup_auth_manager):
        """filename in listdir doesn't start with user_id prefix → skip."""
        manager, admin, alice, astrodex_dir, images_dir = setup_auth_manager
        user_id = alice.user_id

        # Create a file that belongs to a DIFFERENT user
        other_user_file = images_dir / "other_user_12345_pic.jpg"
        other_user_file.write_bytes(b"other")

        manager.delete_user(user_id, current_user_id=admin.user_id)
        assert manager.get_user_by_id(user_id) is None
        # Other user's file should remain
        assert other_user_file.exists()

    def test_listdir_path_traversal_guard(self, tmp_path, monkeypatch, setup_auth_manager):
        """normpath resolves outside images_dir → skip."""
        manager, admin, alice, astrodex_dir, images_dir = setup_auth_manager
        user_id = alice.user_id

        # Create a file matching the prefix
        img_file = images_dir / f"{user_id}_legit.jpg"
        img_file.write_bytes(b"data")

        original_normpath = os.path.normpath

        def _mock_normpath(path):
            if f"{user_id}_legit" in str(path) and "astrodex_images" in str(path):
                # Return a path outside the images dir to trigger the traversal guard
                return str(tmp_path / "outside" / f"{user_id}_legit.jpg")
            return original_normpath(path)

        monkeypatch.setattr(os.path, "normpath", _mock_normpath)

        manager.delete_user(user_id, current_user_id=admin.user_id)
        assert manager.get_user_by_id(user_id) is None


# ---------------------------------------------------------------------------
# Merged from former test_coverage_edge_cases.py
# ---------------------------------------------------------------------------


def test_auth_delete_user_cleans_up_astrodex_files_and_images(tmp_path, monkeypatch):
    from utils import auth

    manager = auth.UserManager()
    admin = manager.get_user_by_username(auth.DEFAULT_ADMIN_USERNAME)
    user = manager.create_user("cov_user", "pw", auth.ROLE_USER)

    astrodex_dir = tmp_path / "astrodex"
    images_dir = tmp_path / "astrodex_images"
    astrodex_dir.mkdir()
    images_dir.mkdir()

    monkeypatch.setattr("observation.astrodex.ASTRODEX_DIR", str(astrodex_dir))
    monkeypatch.setattr("observation.astrodex.ASTRODEX_IMAGES_DIR", str(images_dir))

    astrodex_payload = {"items": [{"pictures": [{"filename": f"{user.user_id}_img.jpg"}]}]}
    (astrodex_dir / f"{user.user_id}_astrodex.json").write_text(json.dumps(astrodex_payload), encoding="utf-8")
    (images_dir / f"{user.user_id}_img.jpg").write_bytes(b"x")
    (images_dir / f"{user.user_id}_other.jpg").write_bytes(b"y")

    manager.delete_user(user.user_id, current_user_id=admin.user_id)
    assert manager.get_user_by_id(user.user_id) is None
    assert documents.get_document(user.user_id, 'astrodex') is None
    assert not (images_dir / f"{user.user_id}_img.jpg").exists()
    assert not (images_dir / f"{user.user_id}_other.jpg").exists()


# ---------------------------------------------------------------------------
# Merged from former test_locations_coverage.py
# ---------------------------------------------------------------------------


class TestAuthLocationEdgeArcs:
    @pytest.fixture
    def manager(self, tmp_path, monkeypatch):
        from utils import auth as auth_module

        manager = auth_module.UserManager()
        return manager

    def test_validate_location_id_key_non_string_rejected(self, manager):
        ok, msg = manager.validate_user_preferences({'location': {'default_location_id': 123}})
        assert ok is False
        assert 'default_location_id' in msg

    def test_validate_location_non_dict_rejected(self, manager):
        ok, msg = manager.validate_user_preferences({'location': 'junk'})
        assert ok is False

    def test_validate_location_list_key_non_list_rejected(self, manager):
        ok, msg = manager.validate_user_preferences({'location': {'order': 'not-a-list'}})
        assert ok is False

    def test_prefs_block_non_dict_location_normalized(self, manager):
        user = manager.create_user(f'edge_{uuid.uuid4().hex[:8]}', 'password123', 'user')
        user.preferences['location'] = 'garbage'
        block = manager._get_location_prefs_block(user)
        assert block['attributed_location_ids'] == []

    def test_set_location_prefs_unknown_user_raises(self, manager):
        with pytest.raises(ValueError, match='User not found'):
            manager.set_user_location_prefs('ghost-user', active_location_id='x')

    def test_set_location_prefs_invalid_value_raises(self, manager):
        user = manager.create_user(f'edge_{uuid.uuid4().hex[:8]}', 'password123', 'user')
        with pytest.raises(ValueError):
            manager.set_user_location_prefs(user.user_id, attributed_location_ids=[123])

    def test_reset_active_location_unknown_user_is_noop(self, manager):
        manager.reset_active_location_on_login('ghost-user')  # must not raise

    def test_attribution_noop_when_already_consistent(self, manager):
        user = manager.create_user(f'edge_{uuid.uuid4().hex[:8]}', 'password123', 'user')
        manager.set_location_attribution('loc-1', [user.user_id])
        # Second identical call: user already holds loc-1 -> no state change
        manager.set_location_attribution('loc-1', [user.user_id])
        prefs = get_user_location_prefs(manager.get_user_by_id(user.user_id))
        assert prefs['attributed_location_ids'].count('loc-1') == 1


class TestAccountScope:
    """Local/global account scope on the User model and through UserManager."""

    def test_defaults_to_global(self, isolated_user_manager):
        user = isolated_user_manager.create_user("scoped", "secret", auth.ROLE_USER)

        assert user.account_scope == auth.ACCOUNT_SCOPE_GLOBAL
        assert user.is_local_account() is False

    def test_create_user_accepts_local_scope(self, isolated_user_manager):
        user = isolated_user_manager.create_user(
            "localuser", "secret", auth.ROLE_USER, account_scope=auth.ACCOUNT_SCOPE_LOCAL
        )

        assert user.account_scope == auth.ACCOUNT_SCOPE_LOCAL
        assert user.is_local_account() is True

    def test_create_user_rejects_invalid_scope(self, isolated_user_manager):
        with pytest.raises(ValueError, match="Invalid account scope"):
            isolated_user_manager.create_user("bad", "secret", auth.ROLE_USER, account_scope="planetary")

    def test_update_user_changes_scope(self, isolated_user_manager):
        user = isolated_user_manager.create_user("mover", "secret", auth.ROLE_USER)

        updated = isolated_user_manager.update_user(user.user_id, account_scope=auth.ACCOUNT_SCOPE_LOCAL)

        assert updated.account_scope == auth.ACCOUNT_SCOPE_LOCAL

    def test_update_user_rejects_invalid_scope(self, isolated_user_manager):
        user = isolated_user_manager.create_user("mover2", "secret", auth.ROLE_USER)

        with pytest.raises(ValueError, match="Invalid account scope"):
            isolated_user_manager.update_user(user.user_id, account_scope="orbital")

    def test_scope_survives_a_save_load_round_trip(self, isolated_user_manager):
        isolated_user_manager.create_user("persisted", "secret", auth.ROLE_USER, account_scope=auth.ACCOUNT_SCOPE_LOCAL)

        reloaded = auth.UserManager()

        assert reloaded.get_user_by_username("persisted").account_scope == auth.ACCOUNT_SCOPE_LOCAL

    def test_legacy_entry_without_the_key_loads_as_global(self):
        """Entries written before this field existed need no migration."""
        user = auth.User.from_dict(
            {
                'user_id': 'legacy-1',
                'username': 'legacy',
                'password_hash': 'hash',
                'role': auth.ROLE_USER,
            }
        )

        assert user.account_scope == auth.ACCOUNT_SCOPE_GLOBAL

    def test_unknown_stored_scope_falls_back_to_global(self):
        """A typo in a hand-edited users.json must not invalidate the whole file."""
        user = auth.User.from_dict(
            {
                'user_id': 'legacy-2',
                'username': 'typo',
                'password_hash': 'hash',
                'role': auth.ROLE_USER,
                'account_scope': 'lokal',
            }
        )

        assert user.account_scope == auth.ACCOUNT_SCOPE_GLOBAL

    def test_list_users_exposes_scope(self, isolated_user_manager):
        isolated_user_manager.create_user("listed", "secret", auth.ROLE_USER, account_scope=auth.ACCOUNT_SCOPE_LOCAL)

        entry = next(u for u in isolated_user_manager.list_users() if u['username'] == 'listed')

        assert entry['account_scope'] == auth.ACCOUNT_SCOPE_LOCAL


class TestTotpUserModel:
    """TOTP fields on the User model."""

    def test_defaults_are_falsy(self):
        user = auth.User(username="u", password_hash="h", role=auth.ROLE_USER)

        assert user.totp_secret is None
        assert user.totp_enabled is False
        assert user.totp_confirmed_at is None

    def test_legacy_entry_without_totp_keys_loads(self):
        user = auth.User.from_dict(
            {
                'user_id': 'legacy-3',
                'username': 'legacy',
                'password_hash': 'hash',
                'role': auth.ROLE_USER,
            }
        )

        assert (user.totp_secret, user.totp_enabled, user.totp_confirmed_at) == (None, False, None)

    def test_enabled_without_a_secret_is_coerced_off(self):
        """A secretless "enabled" entry would otherwise lock the account out entirely."""
        user = auth.User.from_dict(
            {
                'user_id': 'broken',
                'username': 'broken',
                'password_hash': 'hash',
                'role': auth.ROLE_USER,
                'totp_enabled': True,
            }
        )

        assert user.totp_enabled is False

    def test_to_dict_from_dict_round_trip(self):
        secret = pyotp.random_base32()
        original = auth.User(
            username="rt",
            password_hash="h",
            role=auth.ROLE_USER,
            account_scope=auth.ACCOUNT_SCOPE_LOCAL,
            totp_secret=secret,
            totp_enabled=True,
            totp_confirmed_at="2026-09-22T12:00:00+00:00",
        )

        restored = auth.User.from_dict(original.to_dict())

        assert restored.totp_secret == secret
        assert restored.totp_enabled is True
        assert restored.totp_confirmed_at == "2026-09-22T12:00:00+00:00"
        assert restored.account_scope == auth.ACCOUNT_SCOPE_LOCAL

    def test_verify_totp_accepts_a_current_code(self):
        secret = pyotp.random_base32()
        user = auth.User(username="v", password_hash="h", role=auth.ROLE_USER, totp_secret=secret)

        assert user.verify_totp(pyotp.TOTP(secret).now()) is True

    def test_verify_totp_rejects_a_wrong_code(self):
        secret = pyotp.random_base32()
        user = auth.User(username="v", password_hash="h", role=auth.ROLE_USER, totp_secret=secret)

        assert user.verify_totp("000000") is False

    @pytest.mark.parametrize('stored, accepted', [(-1, True), (0, False), (1, False), (2, True), (1000, True)])
    def test_a_code_must_be_newer_than_the_last_one(self, monkeypatch, stored, accepted):
        """A last step that no code can have yet dates from before the server clock was set back: it
        does not lock the account until that time."""
        secret = pyotp.random_base32()
        totp = pyotp.TOTP(secret)
        monkeypatch.setattr('time.time', lambda: 1_800_000_015)
        now_step = totp.timecode(1_800_000_015)
        user = auth.User(
            username="v",
            password_hash="h",
            role=auth.ROLE_USER,
            totp_secret=secret,
            totp_last_step=now_step + stored,
        )

        assert user.spend_totp_code(totp.at(1_800_000_015)) is accepted
        assert user.totp_last_step == (now_step if accepted else now_step + stored)

    @pytest.mark.parametrize('stored', ['59', True, None, 3.5, [1]])
    def test_a_stored_step_that_is_not_a_number_is_ignored(self, stored):
        user = auth.User(username="v", password_hash="h", role=auth.ROLE_USER, totp_last_step=stored)
        assert user.totp_last_step is None

    def test_verify_totp_without_a_secret_is_false(self):
        user = auth.User(username="v", password_hash="h", role=auth.ROLE_USER)

        assert user.verify_totp("123456") is False

    def test_verify_totp_with_empty_code_is_false(self):
        secret = pyotp.random_base32()
        user = auth.User(username="v", password_hash="h", role=auth.ROLE_USER, totp_secret=secret)

        assert user.verify_totp("") is False

    def test_verify_totp_swallows_exceptions_from_a_corrupt_secret(self):
        """A totp_secret that isn't valid base32 (e.g. hand-edited users.json) must not
        raise out of verify_totp - it's a login-path check and must fail closed."""
        user = auth.User(username="v", password_hash="h", role=auth.ROLE_USER, totp_secret="not-valid-base32!!")

        assert user.verify_totp("123456") is False

    def test_provisioning_uri_carries_issuer_and_username(self):
        secret = pyotp.random_base32()
        user = auth.User(username="astro", password_hash="h", role=auth.ROLE_USER, totp_secret=secret)

        uri = user.get_totp_uri()

        assert uri.startswith("otpauth://totp/")
        assert "astro" in uri
        assert f"secret={secret}" in uri
        assert "issuer=MyAstroBoard" in uri

    def test_provisioning_uri_requires_a_secret(self):
        user = auth.User(username="astro", password_hash="h", role=auth.ROLE_USER)

        with pytest.raises(ValueError, match="No TOTP secret"):
            user.get_totp_uri()


class TestUserManagerTotpLifecycle:
    """start / confirm / disable, and the admin forced-disable path."""

    def test_setup_persists_an_unconfirmed_secret(self, isolated_user_manager):
        user = isolated_user_manager.create_user("enroller", "secret", auth.ROLE_USER)

        updated = isolated_user_manager.start_totp_setup(user.user_id, "secret")

        assert updated.totp_secret
        assert updated.totp_enabled is False
        assert updated.totp_confirmed_at is None

    def test_setup_is_written_to_disk_immediately(self, isolated_user_manager):
        """gunicorn runs several workers: a pending secret held in memory would be
        missing from whichever worker handles the confirm request."""
        user = isolated_user_manager.create_user("enroller2", "secret", auth.ROLE_USER)
        isolated_user_manager.start_totp_setup(user.user_id, "secret")

        reloaded = auth.UserManager()

        assert reloaded.get_user_by_id(user.user_id).totp_secret is not None

    def test_restarting_setup_regenerates_the_secret(self, isolated_user_manager):
        user = isolated_user_manager.create_user("enroller3", "secret", auth.ROLE_USER)

        first = isolated_user_manager.start_totp_setup(user.user_id, "secret").totp_secret
        second = isolated_user_manager.start_totp_setup(user.user_id, "secret").totp_secret

        assert first != second

    def test_setup_rejected_once_2fa_is_already_enabled(self, isolated_user_manager):
        """Regenerating the secret on an active account would silently turn 2FA off
        with no re-authentication, bypassing the password check disable_totp()
        requires - the account must go through disable_totp() first."""
        user = isolated_user_manager.create_user("already-on", "secret", auth.ROLE_USER)
        secret = isolated_user_manager.start_totp_setup(user.user_id, "secret").totp_secret
        isolated_user_manager.confirm_totp_setup(user.user_id, pyotp.TOTP(secret).now())

        with pytest.raises(ValueError, match="already enabled"):
            isolated_user_manager.start_totp_setup(user.user_id, "secret")

        # The active secret must survive the rejected attempt untouched.
        still_active = isolated_user_manager.get_user_by_id(user.user_id)
        assert still_active.totp_enabled is True
        assert still_active.totp_secret == secret

    def test_confirm_with_a_valid_code_enables_2fa(self, isolated_user_manager):
        user = isolated_user_manager.create_user("confirmer", "secret", auth.ROLE_USER)
        secret = isolated_user_manager.start_totp_setup(user.user_id, "secret").totp_secret

        updated = isolated_user_manager.confirm_totp_setup(user.user_id, pyotp.TOTP(secret).now())

        assert updated.totp_enabled is True
        assert updated.totp_confirmed_at is not None

    def test_confirm_with_a_wrong_code_is_rejected(self, isolated_user_manager):
        user = isolated_user_manager.create_user("confirmer2", "secret", auth.ROLE_USER)
        isolated_user_manager.start_totp_setup(user.user_id, "secret")

        with pytest.raises(ValueError, match="Invalid two-factor code"):
            isolated_user_manager.confirm_totp_setup(user.user_id, "000000")

        assert isolated_user_manager.get_user_by_id(user.user_id).totp_enabled is False

    def test_confirm_before_setup_is_rejected(self, isolated_user_manager):
        user = isolated_user_manager.create_user("confirmer3", "secret", auth.ROLE_USER)

        with pytest.raises(ValueError, match="has not been started"):
            isolated_user_manager.confirm_totp_setup(user.user_id, "123456")

    def test_the_last_code_accepted_is_stored(self, isolated_user_manager):
        """Every worker process has to refuse it from then on."""
        user = isolated_user_manager.create_user("confirmer4", "secret", auth.ROLE_USER)
        totp = pyotp.TOTP(isolated_user_manager.start_totp_setup(user.user_id, "secret").totp_secret)
        code = totp.now()
        confirmed = isolated_user_manager.confirm_totp_setup(user.user_id, code)

        other_worker = auth.UserManager()

        assert other_worker.get_user_by_id(user.user_id).totp_last_step == confirmed.totp_last_step
        assert other_worker.accept_totp_code(confirmed, code) is None

    def test_a_code_is_not_accepted_for_an_account_that_changed_meanwhile(self, isolated_user_manager):
        user = isolated_user_manager.create_user("confirmer5", "secret", auth.ROLE_USER)
        totp = pyotp.TOTP(isolated_user_manager.start_totp_setup(user.user_id, "secret").totp_secret)
        pending = isolated_user_manager.confirm_totp_setup(user.user_id, totp.now())
        isolated_user_manager.modify_user(user.user_id, lambda stored: setattr(stored, 'totp_last_step', None))
        isolated_user_manager.update_user(user.user_id, password="new-secret")

        assert isolated_user_manager.accept_totp_code(pending, totp.now()) is None

    def test_restarting_from_scratch_forgets_the_last_code(self, isolated_user_manager):
        user = isolated_user_manager.create_user("confirmer6", "secret", auth.ROLE_USER)
        secret = isolated_user_manager.start_totp_setup(user.user_id, "secret").totp_secret
        isolated_user_manager.confirm_totp_setup(user.user_id, pyotp.TOTP(secret).now())

        assert isolated_user_manager.disable_totp(user.user_id).totp_last_step is None

    def test_disable_with_the_right_password_clears_everything(self, isolated_user_manager):
        user = isolated_user_manager.create_user("disabler", "secret", auth.ROLE_USER)
        secret = isolated_user_manager.start_totp_setup(user.user_id, "secret").totp_secret
        isolated_user_manager.confirm_totp_setup(user.user_id, pyotp.TOTP(secret).now())

        updated = isolated_user_manager.disable_totp(user.user_id, "secret")

        assert updated.totp_secret is None
        assert updated.totp_enabled is False
        assert updated.totp_confirmed_at is None

    def test_disable_with_a_wrong_password_is_rejected(self, isolated_user_manager):
        user = isolated_user_manager.create_user("disabler2", "secret", auth.ROLE_USER)
        secret = isolated_user_manager.start_totp_setup(user.user_id, "secret").totp_secret
        isolated_user_manager.confirm_totp_setup(user.user_id, pyotp.TOTP(secret).now())

        with pytest.raises(ValueError, match="Current password is incorrect"):
            isolated_user_manager.disable_totp(user.user_id, "wrong-password")

        assert isolated_user_manager.get_user_by_id(user.user_id).totp_enabled is True

    def test_admin_disable_skips_the_password_check(self, isolated_user_manager):
        """The lost-authenticator recovery path: admin authority is the check."""
        user = isolated_user_manager.create_user("lostphone", "secret", auth.ROLE_USER)
        secret = isolated_user_manager.start_totp_setup(user.user_id, "secret").totp_secret
        isolated_user_manager.confirm_totp_setup(user.user_id, pyotp.TOTP(secret).now())

        updated = isolated_user_manager.disable_totp(user.user_id)

        assert updated.totp_enabled is False
        assert updated.totp_secret is None

    def test_lifecycle_methods_reject_an_unknown_user(self, isolated_user_manager):
        for call in (
            lambda: isolated_user_manager.start_totp_setup("nope", "secret"),
            lambda: isolated_user_manager.confirm_totp_setup("nope", "123456"),
            lambda: isolated_user_manager.disable_totp("nope"),
        ):
            with pytest.raises(ValueError, match="User not found"):
                call()

    def test_list_users_exposes_totp_enabled(self, isolated_user_manager):
        user = isolated_user_manager.create_user("listed2fa", "secret", auth.ROLE_USER)
        secret = isolated_user_manager.start_totp_setup(user.user_id, "secret").totp_secret
        isolated_user_manager.confirm_totp_setup(user.user_id, pyotp.TOTP(secret).now())

        entry = next(u for u in isolated_user_manager.list_users() if u['username'] == 'listed2fa')

        assert entry['totp_enabled'] is True

    def test_list_users_never_exposes_the_secret(self, isolated_user_manager):
        user = isolated_user_manager.create_user("secretive", "secret", auth.ROLE_USER)
        isolated_user_manager.start_totp_setup(user.user_id, "secret")

        entry = next(u for u in isolated_user_manager.list_users() if u['username'] == 'secretive')

        assert 'totp_secret' not in entry


# ---------------------------------------------------------------------------
# One users table shared by several gunicorn workers (one UserManager per process)
# ---------------------------------------------------------------------------


def _second_worker():
    """Another worker's UserManager: its own in-memory copy of the same users table."""
    return auth.UserManager()


def test_stale_worker_write_does_not_revert_other_worker_change(isolated_user_manager):
    worker_a = isolated_user_manager
    user = worker_a.create_user("stargazer", "old-password", auth.ROLE_USER)
    worker_b = _second_worker()
    stale_user_in_a = worker_a.get_user_by_id(user.user_id)

    worker_b.change_own_password(user.user_id, "old-password", "new-password")

    # Worker A changes the user it looked up before B's save
    def _add_subscription(stored):
        stored.push_subscriptions.append({"endpoint": "https://push.example.com/x", "keys": {}})

    worker_a.modify_user(stale_user_in_a.user_id, _add_subscription)

    reread = _second_worker().get_user_by_id(user.user_id)
    assert reread.check_password("new-password")
    assert [s["endpoint"] for s in reread.push_subscriptions] == ["https://push.example.com/x"]


def test_modify_user_returns_none_without_saving_for_unknown_user(isolated_user_manager):
    calls = []
    with patch.object(isolated_user_manager, "save_users", lambda: calls.append(1)):
        assert isolated_user_manager.modify_user("no-such-id", lambda u: calls.append(2)) is None
    assert calls == []


def test_modify_user_returns_mutator_result(isolated_user_manager):
    user = isolated_user_manager.create_user("returns", "pw-123456", auth.ROLE_USER)
    assert isolated_user_manager.modify_user(user.user_id, lambda u: "done") == "done"


def test_authenticate_stamps_last_login_on_fresh_copy(isolated_user_manager):
    worker_a = isolated_user_manager
    user = worker_a.create_user("login-user", "pw-123456", auth.ROLE_USER)
    worker_b = _second_worker()
    worker_b.update_user_preferences(user.user_id, {"language": "fr"})

    authenticated = worker_a.authenticate("login-user", "pw-123456")

    assert authenticated.last_login
    reread = _second_worker().get_user_by_id(user.user_id)
    assert reread.last_login == authenticated.last_login
    assert reread.preferences["language"] == "fr"


def test_second_worker_does_not_create_a_second_default_admin():
    """Both workers start on an empty table; the one that loses the race must adopt the first admin."""
    from db import users_store

    _empty_users_table()
    worker_a = auth.UserManager()
    worker_b = auth.UserManager.__new__(auth.UserManager)
    worker_b.users = {}
    worker_b._users_revision = None
    worker_b._snapshot = {}
    worker_b._write_mutex = worker_a._write_mutex.__class__()

    worker_b.ensure_default_admin()  # its own view is empty, but the table already has an admin

    admins = [u for u in users_store.get_all_users().values() if u["username"] == auth.DEFAULT_ADMIN_USERNAME]
    assert len(admins) == 1


def test_nested_users_writes_share_one_transaction(isolated_user_manager):
    """A failure after a nested write rolls the nested write back too."""
    from db import users_store

    with pytest.raises(RuntimeError):
        with isolated_user_manager._exclusive_write():
            isolated_user_manager.create_user("inner", "pw-123456", auth.ROLE_USER)
            raise RuntimeError("outer step failed")
    assert all(u["username"] != "inner" for u in users_store.get_all_users().values())
    assert isolated_user_manager.get_user_by_username("inner") is None


def test_create_user_hashes_the_password_outside_the_write_transaction(isolated_user_manager, monkeypatch):
    """scrypt runs before the database write lock is taken, so a slow CPU does not stall other writers."""
    from db import engine

    open_transaction_while_hashing = []
    real_hash = auth.generate_password_hash

    def recording_hash(password):
        open_transaction_while_hashing.append(engine._current_connection() is not None)
        return real_hash(password)

    monkeypatch.setattr(auth, "generate_password_hash", recording_hash)
    user = isolated_user_manager.create_user("hashed-early", "pw-123456", auth.ROLE_USER)

    assert open_transaction_while_hashing == [False]
    assert check_password_hash(user.password_hash, "pw-123456")


def test_create_user_refuses_a_name_taken_while_the_password_was_hashed(isolated_user_manager, monkeypatch):
    """Another worker creating the same name during the hash wins; the second creation is refused."""
    from db import users_store

    real_hash = auth.generate_password_hash
    raced = []

    def hash_while_another_worker_creates(password):
        if not raced:
            raced.append(True)
            auth.UserManager().create_user("raced", "other-pw-1", auth.ROLE_USER)
        return real_hash(password)

    monkeypatch.setattr(auth, "generate_password_hash", hash_while_another_worker_creates)
    with pytest.raises(ValueError, match="already exists"):
        isolated_user_manager.create_user("raced", "pw-123456", auth.ROLE_USER)

    assert [u["username"] for u in users_store.get_all_users().values()].count("raced") == 1


class TestUsernamesIgnoreCase:
    """One name, whatever its case: no "Emeric" next to "emeric", and either spelling signs in."""

    def test_creating_a_name_that_differs_only_by_case_is_refused(self, isolated_user_manager):
        isolated_user_manager.create_user('Emeric', 'password-1', auth.ROLE_USER)
        with pytest.raises(ValueError, match='already exists'):
            isolated_user_manager.create_user('eMERIC', 'password-2', auth.ROLE_USER)

    def test_renaming_to_a_name_that_differs_only_by_case_is_refused(self, isolated_user_manager):
        isolated_user_manager.create_user('Emeric', 'password-1', auth.ROLE_USER)
        gael = isolated_user_manager.create_user('Gael', 'password-2', auth.ROLE_USER)
        with pytest.raises(ValueError, match='already taken'):
            isolated_user_manager.update_user(gael.user_id, username='emeric')

    def test_changing_the_case_of_ones_own_name_is_allowed(self, isolated_user_manager):
        user = isolated_user_manager.create_user('emeric', 'password-1', auth.ROLE_USER)
        assert isolated_user_manager.update_user(user.user_id, username='Emeric').username == 'Emeric'

    def test_sign_in_with_another_case(self, isolated_user_manager):
        isolated_user_manager.create_user('Emeric', 'password-1', auth.ROLE_USER)
        user = isolated_user_manager.authenticate('emeric', 'password-1')
        assert user is not None and user.username == 'Emeric'

    def test_older_accounts_differing_only_by_case_keep_their_exact_names(self, isolated_user_manager):
        """Accounts from before this rule: each answers to its exact name, an ambiguous spelling to none."""
        from db import users_store

        upper = auth.User(username='Emeric', password_hash='x', role=auth.ROLE_USER)
        lower = auth.User(username='emeric', password_hash='x', role=auth.ROLE_USER)
        users_store.upsert_users([upper.to_dict(), lower.to_dict()])
        manager = auth.UserManager()

        assert manager.get_user_by_username('Emeric').user_id == upper.user_id
        assert manager.get_user_by_username('emeric').user_id == lower.user_id
        assert manager.get_user_by_username('EMERIC') is None

    def test_non_text_names_never_match(self):
        assert auth._same_username(None, 'emeric') is False


class TestStartupTabs:
    """The startup tab choice in My settings: one list in the browser and the server, every
    entry a real sub-tab, and the saved choices of moved sub-tabs carried over."""

    ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

    def _read(self, *parts):
        with open(os.path.join(self.ROOT, *parts), encoding='utf-8') as handle:
            return handle.read()

    def _browser_lists(self):
        source = self._read('static', 'js', 'auth.js')
        block = re.search(r'const startupSubtabsByMain = \{(.*?)\n\};', source, re.S).group(1)
        return {
            main: tuple(re.findall(r"'([a-z-]+)'", subtabs))
            for main, subtabs in re.findall(r"'([a-z-]+)': \[([^\]]*)\]", block)
        }

    def test_browser_and_server_lists_match(self):
        """static/js/auth.js offers exactly the startup choices the server accepts, in the same order."""
        assert self._browser_lists() == auth.STARTUP_SUBTABS_BY_MAIN

    def test_every_main_tab_is_offered_in_the_settings_form(self):
        """The startup main tab select lists every main tab the server accepts."""
        form = re.search(
            r'<select id="pref-startup-main-tab"[^>]*>(.*?)</select>', self._read('templates', 'index.html'), re.S
        )
        assert set(re.findall(r'<option value="([a-z-]+)"', form.group(1))) == auth.ALLOWED_STARTUP_MAIN_TABS

    def test_every_startup_subtab_exists(self):
        """Each offered sub-tab is a button of its main tab: in the template, or one of the
        SkyTonight sections skytonight.js builds (Plan My Night keeps its own name)."""
        template = self._read('templates', 'index.html')
        sections = re.search(r'const sections = \[(.*?)\]\.filter', self._read('static', 'js', 'skytonight.js'), re.S)
        built = {
            'plan-my-night' if key == 'plan' else f'skytonight-{key}'
            for key in re.findall(r"key: '([a-z]+)'", sections.group(1))
        }
        for main, subtabs in auth.STARTUP_SUBTABS_BY_MAIN.items():
            start = template.index(f'<div id="{main}-tab"')
            following = re.search(r'<div id="[a-z-]+-tab" class="main-tab-content', template[start + 1 :])
            end = start + 1 + following.start() if following else len(template)
            in_template = set(re.findall(r'data-subtab="([a-z-]+)"', template[start:end]))
            available = in_template | built if main == 'skytonight' else in_template
            assert set(subtabs) <= available, main

    @pytest.mark.parametrize(
        'saved, expected',
        [
            (('astrodex', 'plan-my-night'), ('skytonight', 'plan-my-night')),
            (('spaceflight', 'iss'), ('spaceflight', 'orbital-stations')),
            (('parameters', 'configuration'), ('parameters', 'skytonight-settings')),
            (('astrodex', 'wishlist'), ('astrodex', 'wishlist')),
        ],
        ids=['plan-moved-to-skytonight', 'iss-renamed', 'configuration-split', 'unchanged'],
    )
    def test_saved_choice_of_a_moved_subtab_is_carried_over(self, saved, expected):
        """A user who opened the app on a sub-tab that moved still lands on it."""
        prefs = auth.UserManager.sanitize_user_preferences({'startup_main_tab': saved[0], 'startup_subtab': saved[1]})
        assert (prefs['startup_main_tab'], prefs['startup_subtab']) == expected

    def test_moved_choice_is_saved_back_and_valid(self, isolated_user_manager):
        """Reading the preferences stores the carried-over choice, which then passes validation."""
        manager = isolated_user_manager
        user = manager.create_user('alice', 'pass', auth.ROLE_USER)
        user.preferences = {'startup_main_tab': 'astrodex', 'startup_subtab': 'plan-my-night'}
        prefs = manager.get_user_preferences(user.user_id)
        assert (prefs['startup_main_tab'], prefs['startup_subtab']) == ('skytonight', 'plan-my-night')
        assert manager.validate_user_preferences(prefs) == (True, '')

    def test_unknown_subtab_name_is_refused(self):
        """A sub-tab that never existed is not a valid startup choice."""
        valid, error = auth.UserManager.validate_user_preferences({'startup_subtab': 'no-such-tab'})
        assert not valid and 'startup_subtab' in error

    def test_stored_name_of_a_moved_subtab_stays_valid(self):
        """An account saved before a sub-tab moved still passes validation: it is mapped on read."""
        for _main, subtab in auth._MOVED_STARTUP_SUBTABS:
            assert auth.UserManager.validate_user_preferences({'startup_subtab': subtab}) == (True, '')

    def test_one_account_on_a_moved_subtab_does_not_drop_every_account(self, isolated_user_manager):
        """After an upgrade, an account that opened on the old ISS sub-tab loads with the others."""
        manager = isolated_user_manager
        alice = manager.create_user('alice', 'pass', auth.ROLE_USER)
        manager.create_user('bob', 'pass', auth.ROLE_USER)
        alice.preferences = {'startup_main_tab': 'spaceflight', 'startup_subtab': 'iss'}
        manager.save_users()
        manager.load_users()
        assert {user.username for user in manager.users.values()} >= {'alice', 'bob'}
        prefs = manager.get_user_preferences(alice.user_id)
        assert (prefs['startup_main_tab'], prefs['startup_subtab']) == ('spaceflight', 'orbital-stations')


# ---------------------------------------------------------------------------
# A save that fails leaves nothing behind, and one account never affects another
# ---------------------------------------------------------------------------

# Built from its code point: a lone UTF-16 surrogate, valid in a JSON body, impossible to store.
_UNSTORABLE = 'x' + chr(0xD800)


def _store_raw_account(user_id, **changes):
    """Write an account record straight to the database, as an older version may have left it."""
    from db import users_store

    record = users_store.get_user(user_id)
    assert record is not None
    record.update(changes)
    users_store.upsert_users([record])


class TestFailedAccountSave:
    def test_unsaved_change_is_dropped(self, isolated_user_manager):
        """A change whose save fails is not kept in memory, and the next sign-in and save work."""
        manager = isolated_user_manager
        alice = manager.create_user('alice', 'password123', auth.ROLE_USER)
        manager.create_user('bob', 'password123', auth.ROLE_USER)

        def _break(user):
            user.preferences['language'] = 'fr'
            user.push_subscriptions.append({'endpoint': _UNSTORABLE})

        with pytest.raises(UnicodeEncodeError):
            manager.modify_user(alice.user_id, _break)

        reloaded = manager.get_user_by_id(alice.user_id)
        assert reloaded.preferences['language'] == 'en'
        assert reloaded.push_subscriptions == []
        assert manager.authenticate('bob', 'password123') is not None
        assert manager.authenticate('alice', 'password123') is not None

    def test_account_that_was_not_stored_does_not_exist(self, isolated_user_manager):
        """An account whose creation fails is not left in memory."""
        manager = isolated_user_manager
        with pytest.raises(UnicodeEncodeError):
            manager.create_user(_UNSTORABLE, 'password123', auth.ROLE_USER)

        assert [user.username for user in manager.all_users()] == [auth.DEFAULT_ADMIN_USERNAME]
        assert manager.authenticate(auth.DEFAULT_ADMIN_USERNAME, auth.DEFAULT_ADMIN_PASSWORD) is not None

    def test_failed_commit_is_retried_by_the_next_save(self, isolated_user_manager, monkeypatch):
        """A save rolled back at commit time does not count as saved."""
        from contextlib import contextmanager

        manager = isolated_user_manager
        alice = manager.create_user('alice', 'password123', auth.ROLE_USER)
        real_transaction = auth.db_transaction

        @contextmanager
        def _disk_full():
            with real_transaction() as conn:
                yield conn
                raise OSError('disk full')

        monkeypatch.setattr(auth, 'db_transaction', _disk_full)
        with pytest.raises(OSError):
            manager.update_user_preferences(alice.user_id, {'theme_mode': 'dark'})
        monkeypatch.setattr(auth, 'db_transaction', real_transaction)

        assert manager.get_user_by_id(alice.user_id).preferences['theme_mode'] == 'auto'
        manager.update_user_preferences(alice.user_id, {'theme_mode': 'dark'})
        assert auth.UserManager().get_user_by_id(alice.user_id).preferences['theme_mode'] == 'dark'

    def test_reload_never_discards_a_change_being_saved(self, isolated_user_manager, monkeypatch):
        """A thread that reloads the accounts cannot replace them under a thread that saves one."""
        import threading

        from db import users_store

        manager = isolated_user_manager
        alice = manager.create_user('alice', 'password123', auth.ROLE_USER)
        reading, changed = threading.Event(), threading.Event()
        real_read = users_store.get_all_users

        def _slow_read():
            data = real_read()
            if threading.current_thread() is reader:
                reading.set()
                changed.wait(1)
            return data

        monkeypatch.setattr(users_store, 'get_all_users', _slow_read)
        reader = threading.Thread(target=manager.all_users)
        manager.invalidate_cache()
        reader.start()
        assert reading.wait(5)

        def _change(user):
            user.preferences['theme_mode'] = 'dark'
            changed.set()
            reader.join(5)

        manager.modify_user(alice.user_id, _change)

        assert auth.UserManager().get_user_by_id(alice.user_id).preferences['theme_mode'] == 'dark'


class TestPreferencePayloads:
    @pytest.mark.parametrize(
        'preferences, named',
        [
            ({'dso_saved_views': [{'id': 'v1', 'name': _UNSTORABLE, 'filters': {}}]}, 'dso_saved_views'),
            ({'dso_saved_views': [{'id': 'v1', 'name': 'a', 'filters': {'filterRaw': _UNSTORABLE}}]}, 'filterRaw'),
            ({'achievements_seen': [_UNSTORABLE]}, 'achievements_seen'),
            ({'location': {'order': [_UNSTORABLE]}}, 'order'),
            ({'location': {'active_location_id': _UNSTORABLE}}, 'active_location_id'),
            ({'location': {'order': ['x' * 65]}}, 'order'),
            ({'location': {'order': ['id'] * 51}}, 'order'),
            ({'notifications': {'disabled_location_ids': [_UNSTORABLE]}}, 'disabled_location_ids'),
            ({'notifications': {'disabled_location_ids': 'id'}}, 'disabled_location_ids'),
            ({'notifications': {'enabled': 'yes'}}, 'enabled'),
            ({'notifications': {'triggers': ['N1']}}, 'triggers'),
            ({'notifications': {'triggers': {'N1': 'on'}}}, 'N1'),
            ({'notifications': {'triggers': {'N1': {'enabled': 1}}}}, 'enabled'),
            ({'notifications': {'triggers': {'N7': {'kp_threshold': float('nan')}}}}, 'kp_threshold'),
            ({'startup_main_tab': ['skytonight']}, 'startup_main_tab'),
            ({'startup_subtab': {}}, 'startup_subtab'),
            ({'theme_mode': []}, 'theme_mode'),
            ({'language': []}, 'language'),
        ],
    )
    def test_invalid_value_is_refused(self, isolated_user_manager, preferences, named):
        """A value of the wrong type, too long or impossible to store is refused, and nothing changes."""
        manager = isolated_user_manager
        user = manager.create_user('alice', 'password123', auth.ROLE_USER)
        before = manager.get_user_preferences(user.user_id)

        with pytest.raises(ValueError, match=named) as refusal:
            manager.update_user_preferences(user.user_id, preferences)

        assert type(refusal.value) is ValueError
        assert manager.get_user_preferences(user.user_id) == before

    def test_null_resets_a_preference_to_its_default(self, isolated_user_manager):
        """The "Reset to defaults" button sends null for the notifications: they get their default block back."""
        manager = isolated_user_manager
        user = manager.create_user('alice', 'password123', auth.ROLE_USER)
        manager.update_user_preferences(
            user.user_id, {'theme_mode': 'dark', 'notifications': {'enabled': False, 'triggers': {}}}
        )

        prefs = manager.update_user_preferences(user.user_id, {'theme_mode': None, 'notifications': None})

        assert prefs['theme_mode'] == 'auto'
        assert prefs['notifications'] == auth.DEFAULT_USER_PREFERENCES['notifications']

    def test_null_and_unknown_fields_of_a_block_are_not_stored(self, isolated_user_manager):
        """Inside a block, a null or unknown field is left out; the location pointers may be null."""
        manager = isolated_user_manager
        user = manager.create_user('alice', 'password123', auth.ROLE_USER)

        prefs = manager.update_user_preferences(
            user.user_id,
            {
                'unknown': 'x' * 100_000,
                'wizard': {'completed': True, 'extra': 'x' * 100_000},
                'notifications': {
                    'enabled': False,
                    'extra': {},
                    'disabled_location_ids': None,
                    'triggers': {'N1': {'enabled': False, 'lead_minutes': None, 'extra': 1}, 'N2': None, 'X9': {}},
                },
                'location': {
                    'attributed_location_ids': None,
                    'order': None,
                    'default_location_id': 'home',
                    'active_location_id': None,
                    'extra': 1,
                },
            },
        )

        assert set(prefs) == set(auth.DEFAULT_USER_PREFERENCES)
        assert prefs['wizard'] == {'completed': True}
        assert prefs['notifications'] == {'enabled': False, 'triggers': {'N1': {'enabled': False}}}
        assert set(prefs['location']) == set(auth.DEFAULT_USER_PREFERENCES['location'])
        location = get_user_location_prefs(manager.get_user_by_id(user.user_id))
        assert location['attributed_location_ids'] == get_user_location_prefs(user)['attributed_location_ids']
        assert location['order'] == [] and location['active_location_id'] is None

    def test_payload_of_the_notification_form_is_stored_unchanged(self, isolated_user_manager):
        """What the notification form sends is stored as sent."""
        manager = isolated_user_manager
        user = manager.create_user('alice', 'password123', auth.ROLE_USER)
        sent = {
            'enabled': True,
            'permission_asked': True,
            'disabled_location_ids': [str(uuid.uuid4())],
            'triggers': {f'N{n}': {'enabled': n % 2 == 0, 'lead_minutes': 10080} for n in range(1, 10) if n != 7}
            | {'N7': {'enabled': True, 'kp_threshold': 9}},
        }

        assert manager.update_user_preferences(user.user_id, {'notifications': sent})['notifications'] == sent

    def test_stored_preferences_stay_small(self, isolated_user_manager):
        """The largest preferences that pass the checks stay within 64 KB of characters."""
        manager = isolated_user_manager
        user = manager.create_user('alice', 'password123', auth.ROLE_USER)
        filters = {key: 'x' * cap for key, cap in auth._DSO_VIEW_TEXT_FILTERS.items()}
        filters.update({key: '1234567890.12345' for key in auth._DSO_VIEW_NUMBER_FILTERS})
        ids = ['i' * auth.MAX_LOCATION_ID_LENGTH] * auth.MAX_PREFERENCE_LOCATION_IDS
        prefs = manager.update_user_preferences(
            user.user_id,
            {
                'dso_saved_views': [
                    {'id': f'v{n}', 'name': 'n' * auth.MAX_DSO_VIEW_NAME_LENGTH, 'filters': filters}
                    for n in range(auth.MAX_DSO_SAVED_VIEWS)
                ],
                'achievements_seen': ['b' * 64] * auth.MAX_ACHIEVEMENTS_SEEN,
                'location': {'attributed_location_ids': ids, 'order': ids},
                'notifications': {'disabled_location_ids': ids},
            },
        )
        assert len(json.dumps(prefs)) < 64 * 1024


class TestStoredAccountRepair:
    def test_malformed_preferences_do_not_hide_the_accounts(self, isolated_user_manager):
        """An account stored with malformed preferences loads with the values that are valid."""
        manager = isolated_user_manager
        alice = manager.create_user('alice', 'password123', auth.ROLE_USER)
        manager.create_user('bob', 'password123', auth.ROLE_USER)
        _store_raw_account(
            alice.user_id,
            preferences={
                'theme_mode': 'dark',
                'time_format': 'sundial',
                'density': None,
                'wizard': 'done',
                'notifications': {
                    'enabled': False,
                    'disabled_location_ids': ['a', 3, None],
                    'triggers': {'N1': None, 'N2': 'on', 'N7': {'enabled': False, 'kp_threshold': 'high'}},
                },
                'location': {'attributed_location_ids': ['home', 7], 'order': None, 'default_location_id': 12},
            },
            push_subscriptions=[None, 'x', {'endpoint': 12}, {'endpoint': 'https://push.example.com/a', 'keys': 3}],
        )

        reloaded = auth.UserManager()

        assert {user.username for user in reloaded.all_users()} == {auth.DEFAULT_ADMIN_USERNAME, 'alice', 'bob'}
        stored = reloaded.get_user_by_id(alice.user_id)
        assert stored.preferences == {
            'theme_mode': 'dark',
            'time_format': 'auto',
            'density': 'comfortable',
            'wizard': {'completed': False, 'skipped': False},
            'notifications': {
                'enabled': False,
                'disabled_location_ids': ['a'],
                'triggers': {'N7': {'enabled': False}},
            },
            'location': {'attributed_location_ids': ['home']},
        }
        assert stored.push_subscriptions == [{'endpoint': 'https://push.example.com/a', 'keys': {}}]
        assert reloaded.authenticate('alice', 'password123') is not None

    def test_location_administration_survives_a_malformed_account(self, isolated_user_manager):
        """Attributing and removing a location works when an account holds malformed location settings."""
        manager = isolated_user_manager
        alice = manager.create_user('alice', 'password123', auth.ROLE_USER)
        bob = manager.create_user('bob', 'password123', auth.ROLE_USER)
        _store_raw_account(alice.user_id, preferences={'location': {'attributed_location_ids': None, 'order': None}})

        manager.set_location_attribution('site', [alice.user_id, bob.user_id])
        for user in (alice, bob):
            block = manager.get_user_by_id(user.user_id).preferences['location']
            assert 'site' in block['attributed_location_ids']
        manager.cleanup_location_references('site', None)
        for user in (alice, bob):
            block = manager.get_user_by_id(user.user_id).preferences['location']
            assert 'site' not in block['attributed_location_ids']

    def test_archive_with_a_malformed_block_stays_valid(self, isolated_user_manager):
        """An archived account whose preference blocks are malformed is accepted: they are repaired on load."""
        manager = isolated_user_manager
        record = manager.create_user('alice', 'password123', auth.ROLE_USER).to_dict()
        record['preferences'] = {'notifications': {'triggers': 'x'}, 'location': {'order': [1]}, 'wizard': None}

        assert auth.UserManager.validate_users_json_data({record['user_id']: record}) == (True, '')

    def test_accounts_never_share_the_default_blocks(self):
        """Changing the preferences of a new account leaves the defaults alone."""
        user = auth.User('alice', 'hash', auth.ROLE_USER)
        user.preferences['notifications']['enabled'] = False
        assert auth.DEFAULT_USER_PREFERENCES['notifications']['enabled'] is True


class TestNamesOfMembers:
    """One name on screen is one member: login names and display names share the same space."""

    @staticmethod
    def _member(manager, username, display_name=None):
        user = manager.create_user(username, 'password-123', 'user')
        if display_name:
            manager.update_user_profile(user.user_id, {'display_name': display_name})
        return manager.get_user_by_id(user.user_id)

    @pytest.mark.parametrize(
        'name',
        ['ADMIN', 'ad' + chr(0x34F) + 'min', chr(0x3164) + 'admin', chr(0x430) + 'dmin', chr(0xFF41) + 'dmin'],
    )
    def test_a_display_name_cannot_read_like_another_name(self, isolated_user_manager, name):
        """Neither the login name of the administrator nor another member's display name."""
        manager = isolated_user_manager
        user, other = self._member(manager, 'sam'), self._member(manager, 'lee', 'Orion')
        for taken in (name, 'Ori' + chr(0xFE00) + 'on'):
            with pytest.raises(auth.user_identity.ProfileError, match='already used'):
                manager.update_user_profile(user.user_id, {'display_name': taken})
        assert manager.get_user_by_id(user.user_id).display_name == 'sam'
        assert manager.get_user_by_id(other.user_id).display_name == 'Orion'

    def test_a_member_may_take_their_own_login_name(self, isolated_user_manager):
        user = self._member(isolated_user_manager, 'sam')
        assert isolated_user_manager.update_user_profile(user.user_id, {'display_name': 'Sam'})['display_name'] == 'Sam'

    def test_a_name_stored_before_the_rule_does_not_block_the_profile(self, isolated_user_manager):
        """The member can edit the rest and keep the name."""
        manager = isolated_user_manager
        user = self._member(manager, 'sam', 'Vega')
        stored_name = 'ad' + chr(0x34F) + 'min'
        manager.modify_user(user.user_id, lambda account: account.profile.update(display_name=stored_name))

        profile = manager.update_user_profile(user.user_id, {'display_name': stored_name, 'bio': 'Clear skies'})

        assert (profile['display_name'], profile['bio']) == (stored_name, 'Clear skies')

    def test_a_login_name_cannot_read_like_a_display_name(self, isolated_user_manager):
        """A member without a display name is shown by their login name."""
        manager = isolated_user_manager
        self._member(manager, 'sam', 'Orion')
        lee = self._member(manager, 'lee')
        with pytest.raises(ValueError, match='is the display name of another member'):
            manager.create_user('orion', 'password-123', 'user')
        with pytest.raises(ValueError, match='is the display name of another member'):
            manager.update_user(lee.user_id, username='ORION')
        assert manager.get_user_by_username('orion') is None

    def test_a_login_name_may_be_the_display_name_of_the_same_member(self, isolated_user_manager):
        manager = isolated_user_manager
        sam = self._member(manager, 'sam', 'Orion')
        assert manager.update_user(sam.user_id, username='orion').username == 'orion'

    def test_members_without_a_display_name_stand_in_nobodys_way(self, isolated_user_manager):
        """A login name that shows nothing is not mistaken for the absent name of the others."""
        self._member(isolated_user_manager, 'sam')
        assert isolated_user_manager.create_user(chr(0x3164), 'password-123', 'user')
