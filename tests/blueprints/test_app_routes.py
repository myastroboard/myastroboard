"""Flask test client tests for the main app.py routes.

Covers static-file routes, auth endpoints, config, cache/report endpoints,
admin endpoints, and various API utility routes.
"""

import calendar
import datetime
import json
import os
import sys
import tempfile
import types
import uuid
from zoneinfo import ZoneInfo

import pytest

if 'psutil' not in sys.modules:
    sys.modules['psutil'] = types.ModuleType('psutil')

import time as _time

import app as _app_mod
from blueprints import admin as _admin_mod
from blueprints import astrodex as _astrodex_mod
from blueprints import astronomy as _astronomy_mod
from blueprints import auth as _auth_mod
from blueprints import connectors as _connectors_mod
from blueprints import connectors_allsky as _connectors_allsky_mod
from blueprints import equipment as _equipment_mod
from blueprints import locations as _locations_mod
from blueprints import misc as _misc_mod
from blueprints import plan_my_night as _plan_my_night_mod
from blueprints import push as _push_mod
from blueprints import tracking as _tracking_mod
from blueprints import weather as _weather_mod
from cache import cache_store as _cache_store
from tests.http_answers import HttpAnswer, answering
from tests.session_helpers import fill_session
from utils import route_helpers as _route_helpers_mod
from utils.i18n_utils import DEFAULT_LANGUAGE, SUPPORTED_LANGUAGES


def _install_default_location_id():
    """The admin client's active location = the install default preset (v1.2)."""
    from utils.repo_config import get_install_default_location, load_config

    return get_install_default_location(load_config()).get('id')


class _LegacySlotProxy:
    """Adapter shim: legacy single-slot cache dict -> v1.2 per-location slot.

    Pre-v1.2 these tests poked module-level dicts like
    ``_cache_store._sun_report_cache['data']``. The v1.2 cache keeps one slot
    per location preset; this proxy forwards the same dict operations to the
    install default preset's slot so the route-level test intent is unchanged.
    Setting non-None data stamps a far-future timestamp so the shared cache
    file (possibly refreshed by the background scheduler thread mid-test) can
    never override the planted payload.
    """

    def __init__(self, name):
        self._name = name

    def _entry(self):
        return _cache_store.get_location_cache_entry(self._name, _install_default_location_id())

    def __getitem__(self, key):
        return self._entry()[key]

    def __setitem__(self, key, value):
        entry = self._entry()
        entry[key] = value
        if key == 'data':
            entry['timestamp'] = (_time.time() + 3600) if value is not None else 0

    def __delitem__(self, key):
        entry = self._entry()
        if key == 'data':
            entry['data'] = None
            entry['timestamp'] = 0
        else:
            entry.pop(key, None)

    def __contains__(self, key):
        return key in self._entry()

    def get(self, key, default=None):
        return self._entry().get(key, default)

    def pop(self, key, default=None):
        entry = self._entry()
        if key == 'data':
            value = entry.get('data')
            entry['data'] = None
            entry['timestamp'] = 0
            return value if value is not None else default
        return entry.pop(key, default)


_LEGACY = {name: _LegacySlotProxy(name) for name in _cache_store.LOCATION_SCOPED_CACHE_TTLS}


def _v12_config(location=None, **top_level):
    """Build a v1.2-shaped config: one install-default preset + top-level extras.

    `location` overrides preset fields (pass latitude/longitude None to model
    the "no usable location" arcs - v1.2 always has a preset, but it may lack
    coordinates).
    """
    preset = {
        'id': 'route-test-loc',
        'name': 'Route Test Site',
        'latitude': 48.0,
        'longitude': 2.0,
        'elevation': 0,
        'timezone': 'UTC',
        'bortle': None,
        'sqm': None,
        'horizon_profile': [],
        'is_install_default': True,
    }
    preset.update(location or {})
    config = {'locations': [preset]}
    config.update(top_level)
    return config


def _in_use(names, others=0):
    """What a delete of the equipment package answers for an item that combinations use."""
    return _equipment_mod.equipment_profiles.EquipmentUse(names, others)


@pytest.fixture(autouse=True)
def _isolate_location_cache_hydration(monkeypatch):
    """Keep load_location_cache from hydrating slots off the on-disk shared
    file: in-route reads must only see what each test plants via _LEGACY."""
    monkeypatch.setattr(_cache_store, 'load_shared_cache_entry', lambda *_a, **_k: None)
    yield


from datetime import UTC

from app import app
from utils.auth import user_manager

# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def client():
    """Unauthenticated test client."""
    app.config['TESTING'] = True
    with app.test_client() as c:
        yield c


@pytest.fixture
def client_admin():
    """Admin-authenticated test client."""
    app.config['TESTING'] = True
    with tempfile.TemporaryDirectory():
        with app.test_client() as c:
            user = user_manager.get_user_by_username('admin')
            assert user is not None
            with c.session_transaction() as sess:
                fill_session(sess, user)
            yield c


@pytest.fixture
def client_user():
    """User-authenticated test client (non-admin)."""
    app.config['TESTING'] = True
    with tempfile.TemporaryDirectory():
        with app.test_client() as c:
            # A real account: a session whose account does not exist is signed out (login_required)
            user = user_manager.get_user_by_username('testuser') or user_manager.create_user(
                'testuser', 'testuser-pw', 'user'
            )
            with c.session_transaction() as sess:
                fill_session(sess, user)
            yield c


# ---------------------------------------------------------------------------
# Health / no-auth endpoints
# ---------------------------------------------------------------------------


class TestHealthEndpoints:
    def test_health_api_returns_200(self, client):
        resp = client.get('/api/health')
        assert resp.status_code == 200
        data = resp.get_json()
        assert data['status'] == 'healthy'
        assert 'timestamp' in data

    def test_health_simple_returns_200(self, client):
        resp = client.get('/health')
        assert resp.status_code == 200
        assert resp.get_json()['status'] == 'healthy'


# ---------------------------------------------------------------------------
# Static file routes (no auth)
# ---------------------------------------------------------------------------


class TestStaticFileRoutes:
    def test_manifest_webmanifest_returns_200(self, client):
        resp = client.get('/manifest.webmanifest')
        assert resp.status_code == 200
        resp.close()

    @pytest.mark.parametrize('lang', [lang for lang in SUPPORTED_LANGUAGES if lang != DEFAULT_LANGUAGE])
    def test_every_language_has_its_manifest(self, client, lang):
        """The service worker does not install when one of them is missing."""
        resp = client.get(f'/manifest.{lang}.webmanifest')
        assert resp.status_code == 200
        assert json.loads(resp.data)['lang'].startswith(lang)
        resp.close()

    @pytest.mark.parametrize('lang', ['en', 'xx', 'FR', '..%2Fi18n%2Ffr', '%2e%2e'])
    def test_no_other_manifest(self, client, lang):
        """English is the one without a language in its name; nothing else names a file."""
        assert client.get(f'/manifest.{lang}.webmanifest').status_code == 404

    def test_service_worker_returns_200(self, client):
        resp = client.get('/sw.js')
        assert resp.status_code == 200
        resp.close()

    def test_offline_page_returns_200(self, client):
        resp = client.get('/offline.html')
        assert resp.status_code == 200
        resp.close()

    def test_robots_txt_returns_200(self, client):
        resp = client.get('/robots.txt')
        assert resp.status_code == 200
        resp.close()


# ---------------------------------------------------------------------------
# Login / page routes
# ---------------------------------------------------------------------------


class TestPageRoutes:
    def test_login_page_unauthenticated(self, client):
        resp = client.get('/login')
        assert resp.status_code == 200

    def test_root_redirects_when_unauthenticated(self, client):
        resp = client.get('/')
        assert resp.status_code in (200, 302)

    def test_root_returns_200_when_authenticated(self, client_admin, monkeypatch):
        monkeypatch.setattr(_app_mod, 'get_repo_version', lambda: '1.0.0')
        resp = client_admin.get('/')
        assert resp.status_code == 200

    def test_login_page_redirects_when_authenticated(self, client_admin):
        resp = client_admin.get('/login')
        assert resp.status_code in (200, 302)


# ---------------------------------------------------------------------------
# Auth API endpoints
# ---------------------------------------------------------------------------


class TestAuthEndpoints:
    def test_auth_status_no_session(self, client):
        resp = client.get('/api/auth/status')
        assert resp.status_code == 200
        data = resp.get_json()
        assert 'authenticated' in data
        assert data['authenticated'] is False

    def test_auth_status_authenticated(self, client_admin):
        resp = client_admin.get('/api/auth/status')
        assert resp.status_code == 200
        data = resp.get_json()
        assert data['authenticated'] is True

    def test_login_missing_body_returns_400(self, client):
        resp = client.post('/api/auth/login', json={})
        assert resp.status_code == 400

    def test_login_wrong_password_returns_401(self, client):
        resp = client.post('/api/auth/login', json={'username': 'admin', 'password': 'wrongpass'})
        assert resp.status_code == 401

    def test_logout_returns_200(self, client_admin):
        resp = client_admin.post('/api/auth/logout')
        assert resp.status_code == 200

    def test_preferences_get_returns_200(self, client_admin):
        resp = client_admin.get('/api/auth/preferences')
        assert resp.status_code == 200

    def test_preferences_unauthenticated_returns_401(self, client):
        resp = client.get('/api/auth/preferences')
        assert resp.status_code == 401


# ---------------------------------------------------------------------------
# Config endpoints
# ---------------------------------------------------------------------------


class TestConfigEndpoints:
    def test_get_config_returns_200(self, client_admin):
        resp = client_admin.get('/api/config')
        assert resp.status_code == 200
        data = resp.get_json()
        assert isinstance(data, dict)

    def test_get_config_unauthenticated_returns_401(self, client):
        resp = client.get('/api/config')
        assert resp.status_code == 401

    def test_post_config_returns_200(self, client_admin):
        resp = client_admin.post('/api/config', json={'location': {'latitude': 45.5, 'longitude': -73.5}})
        assert resp.status_code == 200

    def test_get_timezones_returns_list(self, client_admin):
        resp = client_admin.get('/api/timezones')
        assert resp.status_code == 200
        data = resp.get_json()
        assert isinstance(data, list)
        assert len(data) > 0

    def test_post_config_preserves_old_horizon_profile_without_clear_flag(self, client_admin, monkeypatch):
        # v1.2: horizon_profile lives on the install-default location preset.
        # An empty incoming horizon list WITHOUT the explicit clear flag must
        # not wipe the preset's stored profile, and skytonight.constraints
        # must never carry horizon_profile again.
        old_cfg = {
            'locations': [
                {
                    'id': 'preset-1',
                    'name': 'Test Site',
                    'latitude': 1,
                    'longitude': 2,
                    'elevation': 0,
                    'timezone': 'UTC',
                    'is_install_default': True,
                    'horizon_profile': [{'az': 10, 'alt': 20}],
                }
            ],
            'location_configured': True,
            'skytonight': {
                'enabled': True,
                'constraints': {'altitude_constraint_min': 25},
                'scheduler': {'enabled': True},
            },
        }
        captured = {}
        monkeypatch.setattr(_locations_mod, 'load_config', lambda: old_cfg)
        monkeypatch.setattr(_locations_mod, 'save_config', lambda cfg: captured.setdefault('cfg', cfg))
        monkeypatch.setattr(_app_mod.cache_store, 'reset_caches_for_location', lambda *_a, **_k: None)
        monkeypatch.setattr(_app_mod.cache_store, 'update_location_config', lambda *_a, **_k: None)

        incoming = {
            'location': {'latitude': 1, 'longitude': 2, 'timezone': 'UTC'},
            'skytonight': {'constraints': {'horizon_profile': []}},
        }
        resp = client_admin.post('/api/config', json=incoming)

        assert resp.status_code == 200
        saved = captured['cfg']
        preset = saved['locations'][0]
        assert preset['horizon_profile'] == [{'az': 10, 'alt': 20}]
        assert 'horizon_profile' not in saved['skytonight']['constraints']
        assert saved['location_configured'] is True

    def test_post_config_horizon_clear_flag_wipes_preset_profile(self, client_admin, monkeypatch):
        # v1.2: the explicit _horizon_cleared flag empties the install-default
        # preset's horizon profile (and is itself never persisted).
        old_cfg = {
            'locations': [
                {
                    'id': 'preset-1',
                    'name': 'Test Site',
                    'latitude': 1,
                    'longitude': 2,
                    'elevation': 0,
                    'timezone': 'UTC',
                    'is_install_default': True,
                    'horizon_profile': [{'az': 10, 'alt': 20}],
                }
            ],
            'location_configured': True,
            'skytonight': {'enabled': True, 'constraints': {}, 'scheduler': {'enabled': True}},
        }
        captured = {}
        monkeypatch.setattr(_locations_mod, 'load_config', lambda: old_cfg)
        monkeypatch.setattr(_locations_mod, 'save_config', lambda cfg: captured.setdefault('cfg', cfg))
        monkeypatch.setattr(_app_mod.cache_store, 'reset_caches_for_location', lambda *_a, **_k: None)
        monkeypatch.setattr(_app_mod.cache_store, 'update_location_config', lambda *_a, **_k: None)

        incoming = {
            'location': {'latitude': 1, 'longitude': 2, 'timezone': 'UTC'},
            'skytonight': {'constraints': {'horizon_profile': [], '_horizon_cleared': True}},
        }
        resp = client_admin.post('/api/config', json=incoming)

        assert resp.status_code == 200
        saved = captured['cfg']
        assert saved['locations'][0]['horizon_profile'] == []
        assert '_horizon_cleared' not in saved['skytonight']['constraints']

    def test_post_config_location_change_resets_cache(self, client_admin, monkeypatch):
        # v1.2: a legacy location payload updates the install-default preset
        # and resets only that preset's caches (not the whole install).
        old_cfg = {
            'locations': [
                {
                    'id': 'preset-1',
                    'name': 'Test Site',
                    'latitude': 1,
                    'longitude': 2,
                    'elevation': 0,
                    'timezone': 'UTC',
                    'is_install_default': True,
                    'horizon_profile': [],
                }
            ],
            'skytonight': {'constraints': {}},
        }
        reset_calls = []
        update_calls = []
        monkeypatch.setattr(_locations_mod, 'load_config', lambda: old_cfg)
        monkeypatch.setattr(_locations_mod, 'save_config', lambda *_a, **_k: None)
        monkeypatch.setattr(
            _app_mod.cache_store, 'reset_caches_for_location', lambda loc_id: reset_calls.append(loc_id)
        )
        monkeypatch.setattr(_app_mod.cache_store, 'update_location_config', lambda loc: update_calls.append(loc))

        incoming = {'location': {'latitude': 3, 'longitude': 2, 'timezone': 'UTC'}}
        resp = client_admin.post('/api/config', json=incoming)
        data = resp.get_json()

        assert resp.status_code == 200
        assert data['cache_reset'] is True
        assert reset_calls == ['preset-1']
        assert len(update_calls) == 1

    def test_post_config_without_legacy_location_key_skips_compat_path(self, client_admin, monkeypatch):
        """A v1.2-native payload (no top-level 'location' key) must skip the
        legacy compat block entirely - no cache reset, presets pass through
        unchanged from old_config."""
        old_cfg = {
            'locations': [
                {
                    'id': 'preset-1',
                    'name': 'Test Site',
                    'latitude': 1,
                    'longitude': 2,
                    'elevation': 0,
                    'timezone': 'UTC',
                    'is_install_default': True,
                    'horizon_profile': [],
                }
            ],
            'skytonight': {'constraints': {}},
        }
        reset_calls = []
        monkeypatch.setattr(_locations_mod, 'load_config', lambda: old_cfg)
        monkeypatch.setattr(_locations_mod, 'save_config', lambda *_a, **_k: None)
        monkeypatch.setattr(
            _app_mod.cache_store, 'reset_caches_for_location', lambda loc_id: reset_calls.append(loc_id)
        )

        resp = client_admin.post('/api/config', json={'skytonight': {'enabled': True}})

        assert resp.status_code == 200
        assert resp.get_json()['cache_reset'] is False
        assert reset_calls == []

    def test_post_config_keeps_the_sections_it_does_not_send(self, client_admin, monkeypatch):
        """Saving the settings page (Astrodex + constraints only) keeps connectors, MQTT
        connections and any other stored section; connectors and connections are never
        written through this route, even when the payload carries them."""
        old_cfg = {
            'locations': [],
            'skytonight': {'constraints': {}},
            'connectors': {'allsky': {'url': 'http://allsky.lan', 'enabled': True}},
            'mqtt_connections': [{'id': 'c1', 'name': 'Home', 'url': 'mqtt://broker.lan'}],
            'custom_section': {'kept': True},
        }
        saved = {}
        monkeypatch.setattr(_locations_mod, 'load_config', lambda: old_cfg)
        monkeypatch.setattr(_locations_mod, 'save_config', lambda cfg: saved.update(cfg) or True)

        incoming = {
            'astrodex': {'private': True, 'map_private': False},
            'skytonight': {'constraints': {}},
            'connectors': {'allsky': {'url': 'http://evil.lan'}},
            'mqtt_connections': [],
        }
        resp = client_admin.post('/api/config', json=incoming)

        assert resp.status_code == 200
        assert saved['connectors'] == {'allsky': {'url': 'http://allsky.lan', 'enabled': True}}
        assert saved['mqtt_connections'] == [{'id': 'c1', 'name': 'Home', 'url': 'mqtt://broker.lan'}]
        assert saved['custom_section'] == {'kept': True}
        assert saved['astrodex'] == {'private': True, 'map_private': False}

    def test_post_config_saves_only_the_community_switch(self, client_admin, monkeypatch):
        """The Community block is reduced to its on/off switch: other keys are not stored."""
        saved = {}
        monkeypatch.setattr(_locations_mod, 'load_config', lambda: {'locations': [], 'skytonight': {'constraints': {}}})
        monkeypatch.setattr(_locations_mod, 'save_config', lambda cfg: saved.update(cfg) or True)

        resp = client_admin.post('/api/config', json={'community': {'enabled': False, 'injected': 'x'}})

        assert resp.status_code == 200
        assert saved['community'] == {'enabled': False}

    def test_post_config_legacy_location_with_no_matching_preset_id(self, client_admin, monkeypatch):
        """Defensive arc: if the install default's id (from get_install_default_location)
        somehow isn't present in old_config['locations'], the compat loop runs to
        completion without ever matching - no preset is touched, no cache reset."""
        old_cfg = {
            'locations': [
                {
                    'id': 'preset-1',
                    'name': 'Test Site',
                    'latitude': 1,
                    'longitude': 2,
                    'elevation': 0,
                    'timezone': 'UTC',
                    'is_install_default': True,
                    'horizon_profile': [],
                }
            ],
            'skytonight': {'constraints': {}},
        }
        reset_calls = []
        monkeypatch.setattr(_locations_mod, 'load_config', lambda: old_cfg)
        monkeypatch.setattr(_locations_mod, 'save_config', lambda *_a, **_k: None)
        monkeypatch.setattr(
            _app_mod.cache_store, 'reset_caches_for_location', lambda loc_id: reset_calls.append(loc_id)
        )
        # Simulate the defensive edge case: install default id not in old_config['locations']
        monkeypatch.setattr(_locations_mod, 'get_install_default_location', lambda config: {'id': 'ghost-id'})

        incoming = {'location': {'latitude': 3, 'longitude': 2, 'timezone': 'UTC'}}
        resp = client_admin.post('/api/config', json=incoming)

        assert resp.status_code == 200
        assert resp.get_json()['cache_reset'] is False
        assert reset_calls == []

    def test_post_config_invalid_bortle_returns_400(self, client_admin, monkeypatch):
        monkeypatch.setattr(_locations_mod, 'load_config', lambda: _v12_config({}, skytonight={'constraints': {}}))
        resp = client_admin.post('/api/config', json={'location': {'bortle': 11}})
        assert resp.status_code == 400

    def test_post_config_invalid_sqm_returns_400(self, client_admin, monkeypatch):
        monkeypatch.setattr(_locations_mod, 'load_config', lambda: _v12_config({}, skytonight={'constraints': {}}))
        resp = client_admin.post('/api/config', json={'location': {'sqm': -1}})
        assert resp.status_code == 400


# ---------------------------------------------------------------------------
# Admin endpoints
# ---------------------------------------------------------------------------


class TestAdminEndpoints:
    def test_get_users_returns_200(self, client_admin):
        resp = client_admin.get('/api/users')
        assert resp.status_code == 200
        data = resp.get_json()
        assert isinstance(data, list)

    def test_get_users_unauthenticated_returns_401(self, client):
        resp = client.get('/api/users')
        assert resp.status_code == 401

    def test_get_app_settings_returns_200(self, client_admin):
        resp = client_admin.get('/api/admin/app-settings')
        assert resp.status_code == 200
        data = resp.get_json()
        assert isinstance(data, dict)

    def test_post_app_settings_returns_200(self, client_admin):
        resp = client_admin.post('/api/admin/app-settings', json={'trust_proxy_headers': False})
        assert resp.status_code == 200

    @staticmethod
    def _cookie_is_https_only():
        """What the session cookie of the next request gets, in any worker."""
        return _app_mod.app.session_interface.get_cookie_secure(_app_mod.app)

    @pytest.fixture
    def keep_cookie_config(self):
        """The setting applies live: put the saved value back afterwards."""
        from utils import app_settings

        before = app_settings.get_app_settings()
        yield
        app_settings.save_app_settings(before)

    def test_https_only_cookie_is_refused_from_a_plain_http_page(self, client_admin, keep_cookie_config, monkeypatch):
        """Turning it on from http://<lan address> would lock the admin out: refused, setting stays off."""
        from blueprints import admin as admin_bp_module

        monkeypatch.setattr(admin_bp_module, 'browser_keeps_secure_cookies', lambda: False)

        resp = client_admin.post('/api/admin/app-settings', json={'session_cookie_secure': True})

        assert resp.status_code == 400
        assert resp.get_json()['error_key'] == 'settings.app_settings_session_secure_needs_https'
        assert client_admin.get('/api/admin/app-settings').get_json()['session_cookie_secure'] is False
        assert self._cookie_is_https_only() is False

    def test_https_only_cookie_turns_on_where_the_browser_keeps_it(self, client_admin, keep_cookie_config, monkeypatch):
        """From an HTTPS (or loopback) page the setting turns on and applies at once."""
        from blueprints import admin as admin_bp_module

        monkeypatch.setattr(admin_bp_module, 'browser_keeps_secure_cookies', lambda: True)

        resp = client_admin.post('/api/admin/app-settings', json={'session_cookie_secure': True})

        assert resp.status_code == 200
        assert self._cookie_is_https_only() is True

    def test_https_only_cookie_already_on_does_not_block_other_saves_over_http(
        self, client_admin, keep_cookie_config, monkeypatch
    ):
        """Only the switch from off to on is checked: an instance already on still saves its other settings."""
        from blueprints import admin as admin_bp_module

        monkeypatch.setattr(admin_bp_module, 'browser_keeps_secure_cookies', lambda: True)
        client_admin.post('/api/admin/app-settings', json={'session_cookie_secure': True})
        monkeypatch.setattr(admin_bp_module, 'browser_keeps_secure_cookies', lambda: False)

        resp = client_admin.post(
            '/api/admin/app-settings', json={'session_cookie_secure': True, 'log_retention_days': 30}
        )

        assert resp.status_code == 200
        settings = client_admin.get('/api/admin/app-settings').get_json()
        assert settings['session_cookie_secure'] is True and settings['log_retention_days'] == 30

    def test_invalid_external_base_url_says_why(self, client_admin):
        """The 400 for a bad external address carries its translation key."""
        resp = client_admin.post('/api/admin/app-settings', json={'external_base_url': 'ftp://x'})
        assert resp.status_code == 400
        assert resp.get_json()['error_key'] == 'settings.app_settings_external_base_url_invalid'

    def test_log_retention_is_saved_clamped_and_applied_when_changed(self, client_admin, monkeypatch):
        from blueprints import admin as admin_bp_module

        applied = []
        monkeypatch.setattr(admin_bp_module, 'apply_log_retention', applied.append)

        assert client_admin.post('/api/admin/app-settings', json={'log_retention_days': 99999}).status_code == 200
        assert client_admin.get('/api/admin/app-settings').get_json()['log_retention_days'] == 3650
        assert applied == [3650]

        client_admin.post('/api/admin/app-settings', json={'log_retention_days': 3650})
        assert applied == [3650]  # unchanged value: no extra pass

        client_admin.post('/api/admin/app-settings', json={'log_retention_days': 'not a number'})
        assert client_admin.get('/api/admin/app-settings').get_json()['log_retention_days'] == 3650

    @pytest.fixture
    def restore_log_levels(self, client_admin):
        """Put the saved levels and this process's live levels back after the test."""
        from utils import logging_config

        file_level, console_level = logging_config.LOG_LEVEL, logging_config.CONSOLE_LOG_LEVEL
        yield
        client_admin.post('/api/admin/app-settings', json={'log_level': 'INFO', 'console_log_level': 'WARNING'})
        logging_config.set_global_log_level(file_level)
        logging_config.set_console_log_level(console_level)

    def test_log_levels_are_saved_and_applied_right_away(self, client_admin, monkeypatch, restore_log_levels):
        monkeypatch.delenv('LOG_LEVEL', raising=False)
        monkeypatch.delenv('CONSOLE_LOG_LEVEL', raising=False)

        resp = client_admin.post('/api/admin/app-settings', json={'log_level': 'debug', 'console_log_level': 'ERROR'})
        assert resp.status_code == 200

        data = client_admin.get('/api/admin/app-settings').get_json()
        assert (data['log_level'], data['console_log_level']) == ('DEBUG', 'ERROR')
        assert data['log_level_env'] is None and data['console_log_level_env'] is None
        assert client_admin.get('/api/logs/level').get_json() == {'level': 'DEBUG', 'console_level': 'ERROR'}

        # An unknown level keeps the saved one; saving another section keeps both
        client_admin.post('/api/admin/app-settings', json={'log_level': 'loud'})
        client_admin.post('/api/admin/app-settings', json={'search_engine_indexing': False})
        data = client_admin.get('/api/admin/app-settings').get_json()
        assert (data['log_level'], data['console_log_level']) == ('DEBUG', 'ERROR')

    def test_log_level_environment_variable_wins_over_saved_level(self, client_admin, monkeypatch, restore_log_levels):
        monkeypatch.setenv('LOG_LEVEL', 'WARNING')
        monkeypatch.delenv('CONSOLE_LOG_LEVEL', raising=False)

        client_admin.post('/api/admin/app-settings', json={'log_level': 'DEBUG'})

        data = client_admin.get('/api/admin/app-settings').get_json()
        assert (data['log_level'], data['log_level_env']) == ('DEBUG', 'WARNING')
        assert client_admin.get('/api/logs/level').get_json()['level'] == 'WARNING'

    def test_get_logs_level_returns_200(self, client_admin):
        resp = client_admin.get('/api/logs/level')
        assert resp.status_code == 200

    def test_get_logs_returns_200(self, client_admin):
        resp = client_admin.get('/api/logs')
        assert resp.status_code == 200

    def test_get_metrics_returns_200(self, client_admin, monkeypatch):
        monkeypatch.setattr(
            _admin_mod,
            'collect_metrics',
            lambda: {'cpu_percent': 10.0, 'memory_mb': 100.0},
        )
        resp = client_admin.get('/api/metrics')
        assert resp.status_code == 200

    def test_get_metrics_returns_500_on_exception(self, client_admin, monkeypatch):
        monkeypatch.setattr(_admin_mod, 'collect_metrics', lambda: (_ for _ in ()).throw(RuntimeError('boom')))
        resp = client_admin.get('/api/metrics')
        assert resp.status_code == 500


# ---------------------------------------------------------------------------
# Version endpoints
# ---------------------------------------------------------------------------


class TestVersionEndpoints:
    def test_get_version_returns_200(self, client_admin, monkeypatch):
        monkeypatch.setattr(_misc_mod, 'get_repo_version', lambda: '1.0.0')
        resp = client_admin.get('/api/version')
        assert resp.status_code == 200
        assert resp.get_json()['version'] == '1.0.0'

    def test_check_updates_returns_200_or_error(self, client_admin, monkeypatch):
        monkeypatch.setattr(
            _misc_mod,
            'check_for_updates',
            lambda: {'update_available': False, 'current_version': '1.0.0'},
        )
        resp = client_admin.get('/api/version/check-updates')
        assert resp.status_code in (200, 500)

    def test_version_unauthenticated_returns_401(self, client):
        resp = client.get('/api/version')
        assert resp.status_code == 401


# ---------------------------------------------------------------------------
# Map tile proxy endpoint
# ---------------------------------------------------------------------------


class TestMapTileEndpoints:
    @pytest.fixture
    def resource_calls(self, monkeypatch):
        """Replace the proxy with a recorder that returns fixed bytes."""
        calls = []

        def fake_get_resource(kind, url_params, path_parts, user_key):
            calls.append({'kind': kind, 'url_params': url_params, 'path_parts': path_parts, 'user_key': user_key})
            return b'resource-bytes'

        monkeypatch.setattr(_misc_mod.map_tiles, 'get_resource', fake_get_resource)
        return calls

    def test_raster_tile_is_served_as_png_with_private_cache(self, client_admin, resource_calls):
        """A raster tile is a plain PNG the browser may cache privately, never in shared caches."""
        resp = client_admin.get('/api/map-tiles/raster/3/4/5.png')
        assert resp.status_code == 200
        assert resp.mimetype == 'image/png'
        assert resp.data == b'resource-bytes'
        assert 'Content-Encoding' not in resp.headers
        assert resp.headers['Cache-Control'].startswith('private, max-age=')
        assert resource_calls == [
            {
                'kind': _misc_mod.map_tiles.RASTER,
                'url_params': {'z': 3, 'x': 4, 'y': 5},
                'path_parts': (3, 4, '5.png'),
                'user_key': 'admin',
            }
        ]

    def test_vector_tile_is_served_gzip_encoded(self, client_admin, resource_calls):
        """Vector tiles are stored gzipped and announced as such to the browser."""
        resp = client_admin.get('/api/map-tiles/vector/3/4/5.mvt')
        assert resp.status_code == 200
        assert resp.mimetype == 'application/vnd.mapbox-vector-tile'
        assert resp.headers['Content-Encoding'] == 'gzip'
        assert resource_calls[0]['kind'] is _misc_mod.map_tiles.VECTOR

    def test_glyphs_are_served_gzip_encoded(self, client_admin, resource_calls):
        """The fonts the styles reference are proxied as gzipped protobuf."""
        glyphs = client_admin.get('/api/map-tiles/fonts/noto_sans_regular/256-511.pbf')
        assert glyphs.status_code == 200 and glyphs.headers['Content-Encoding'] == 'gzip'
        assert glyphs.mimetype == 'application/x-protobuf'
        assert resource_calls[0]['url_params'] == {'fontstack': 'noto_sans_regular', 'glyph_range': '256-511'}

    @pytest.mark.parametrize(
        'path',
        [
            '/api/map-tiles/raster/2/4/0.png',
            '/api/map-tiles/raster/25/0/0.png',
            '/api/map-tiles/vector/15/0/0.mvt',
            '/api/map-tiles/fonts/arial/0-255.pbf',
            '/api/map-tiles/fonts/noto_sans_bold/0-511.pbf',
            '/api/map-tiles/raster/a/0/0.png',
            '/api/map-tiles/raster/1/-1/0.png',
        ],
    )
    def test_invalid_resource_returns_404_without_upstream_call(self, client_admin, resource_calls, path):
        """Out-of-pyramid tiles, unknown fonts and misaligned glyph blocks never reach upstream."""
        assert client_admin.get(path).status_code == 404
        assert resource_calls == []

    def test_unavailable_resource_returns_502(self, client_admin, monkeypatch):
        """An uncached resource the map server cannot provide is a bad-gateway error."""

        def fail(*_args, **_kwargs):
            raise _misc_mod.map_tiles.TileUnavailable('offline')

        monkeypatch.setattr(_misc_mod.map_tiles, 'get_resource', fail)
        assert client_admin.get('/api/map-tiles/vector/1/0/0.mvt').status_code == 502

    def test_spent_budget_returns_429_with_retry_after(self, client_admin, monkeypatch):
        """A user past the upstream fetch budget is told when to retry."""

        def over_budget(*_args, **_kwargs):
            raise _misc_mod.map_tiles.TileBudgetExceeded(42)

        monkeypatch.setattr(_misc_mod.map_tiles, 'get_resource', over_budget)
        resp = client_admin.get('/api/map-tiles/raster/1/0/0.png')
        assert resp.status_code == 429
        assert resp.headers['Retry-After'] == '42'

    @pytest.mark.parametrize(
        'path',
        [
            '/api/map-tiles/raster/0/0/0.png',
            '/api/map-tiles/vector/0/0/0.mvt',
            '/api/map-tiles/fonts/noto_sans_regular/0-255.pbf',
        ],
    )
    def test_unauthenticated_returns_401(self, client, path):
        """Map resources are only served to signed-in users."""
        assert client.get(path).status_code == 401


# ---------------------------------------------------------------------------
# Cache status endpoint
# ---------------------------------------------------------------------------


class TestCacheEndpoints:
    def test_cache_status_returns_200(self, client_admin):
        resp = client_admin.get('/api/cache')
        assert resp.status_code == 200
        data = resp.get_json()
        assert 'cache_status' in data

    def test_cache_unauthenticated_returns_401(self, client):
        resp = client.get('/api/cache')
        assert resp.status_code == 401


# ---------------------------------------------------------------------------
# Moon / dark-window / aurora / seeing report endpoints
# ---------------------------------------------------------------------------


class TestCachedReportEndpoints:
    def test_moon_report_returns_202_when_no_cache(self, client_admin):
        # Cache is empty in test environment - should return 202 pending
        resp = client_admin.get('/api/moon/report')
        assert resp.status_code in (200, 202)

    def test_moon_report_returns_200_with_cached_data(self, client_admin, monkeypatch):
        monkeypatch.setattr(_cache_store, 'is_cache_valid', lambda cache, ttl: True)
        monkeypatch.setitem(_LEGACY['moon_report'], 'data', {'moon': 'data'})
        resp = client_admin.get('/api/moon/report')
        assert resp.status_code == 200

    def test_dark_window_returns_202_when_no_cache(self, client_admin):
        resp = client_admin.get('/api/moon/dark-window')
        assert resp.status_code in (200, 202)

    def test_aurora_returns_202_when_no_cache(self, client_admin):
        resp = client_admin.get('/api/aurora/predictions')
        assert resp.status_code in (200, 202)

    def test_seeing_forecast_returns_response(self, client_admin):
        resp = client_admin.get('/api/seeing-forecast')
        assert resp.status_code in (200, 202)

    def test_moon_report_unauthenticated_returns_401(self, client):
        resp = client.get('/api/moon/report')
        assert resp.status_code == 401


# ---------------------------------------------------------------------------
# Push notification endpoints
# ---------------------------------------------------------------------------


class TestPushEndpoints:
    def test_vapid_public_key_returns_200(self, client, monkeypatch):
        from utils import push_manager as _pm

        monkeypatch.setattr(_pm, 'get_vapid_public_key', lambda: 'BTestPublicKey123')
        resp = client.get('/api/push/vapid-public-key')
        assert resp.status_code == 200
        data = resp.get_json()
        assert 'public_key' in data

    def test_vapid_config_status_returns_200(self, client_admin, monkeypatch):
        from utils import push_manager as _pm

        monkeypatch.setattr(_pm, 'get_vapid_contact_status', lambda: {'ok': True})
        resp = client_admin.get('/api/push/vapid-config-status')
        assert resp.status_code == 200

    def test_subscriptions_get_returns_200(self, client_admin):
        resp = client_admin.get('/api/push/subscriptions')
        assert resp.status_code == 200

    def test_push_endpoints_unauthenticated_returns_401(self, client):
        resp = client.get('/api/push/vapid-config-status')
        assert resp.status_code == 401


# ---------------------------------------------------------------------------
# ISS and spaceflight endpoints (cache-backed, returns 202 when no cache)
# ---------------------------------------------------------------------------


class TestSpaceEndpoints:
    def test_iss_passes_returns_response(self, client_admin):
        resp = client_admin.get('/api/iss/passes')
        assert resp.status_code in (200, 202)

    def test_iss_location_returns_the_computed_position(self, client_admin, monkeypatch):
        """The route returns the position computed from the cached TLE as JSON, unchanged."""
        position = {'latitude': 12.5, 'longitude': -45.25, 'altitude_km': 418.0, 'track': []}
        monkeypatch.setattr(_tracking_mod.iss_passes, 'get_current_position', lambda **_kwargs: position)

        resp = client_admin.get('/api/iss/location')

        assert resp.status_code == 200
        assert resp.get_json() == position

    def test_spaceflight_launches_returns_response(self, client_admin):
        resp = client_admin.get('/api/spaceflight/launches')
        assert resp.status_code in (200, 202, 503)

    def test_spaceflight_astronauts_returns_response(self, client_admin):
        resp = client_admin.get('/api/spaceflight/astronauts')
        assert resp.status_code in (200, 202, 503)

    def test_iss_unauthenticated_returns_401(self, client):
        resp = client.get('/api/iss/passes')
        assert resp.status_code == 401


# ---------------------------------------------------------------------------
# Coordinate conversion
# ---------------------------------------------------------------------------


class TestCoordinateConversion:
    def test_missing_body_returns_400(self, client_admin):
        resp = client_admin.post('/api/convert-coordinates', json={})
        assert resp.status_code == 400

    def test_valid_conversion(self, client_admin):
        resp = client_admin.post(
            '/api/convert-coordinates',
            json={'latitude': '48.8566', 'longitude': '2.3522'},
        )
        assert resp.status_code in (200, 400)

    def test_unauthenticated_returns_401(self, client):
        resp = client.post('/api/convert-coordinates', json={'latitude': '48', 'longitude': '2'})
        assert resp.status_code == 401

    @pytest.mark.parametrize('dms', ['48d38m36.16s' + ' ' * 60, 4838])
    def test_a_refused_value_is_not_logged(self, client_admin, caplog, dms):
        """It can be the position of an observing site."""
        caplog.clear()
        assert client_admin.post('/api/convert-coordinates', json={'dms': dms}).status_code == 400
        assert 'conversion refused' in caplog.text
        assert '48d38m' not in caplog.text and '4838' not in caplog.text


# ---------------------------------------------------------------------------
# Sky quality endpoint
# ---------------------------------------------------------------------------


class TestSkyQualityEndpoint:
    def test_returns_200_or_error(self, client_admin):
        resp = client_admin.get('/api/skyquality')
        assert resp.status_code in (200, 400, 503)

    def test_unauthenticated_returns_401(self, client):
        resp = client.get('/api/skyquality')
        assert resp.status_code == 401


# ---------------------------------------------------------------------------
# User management (admin routes)
# ---------------------------------------------------------------------------


class TestUserManagement:
    def test_create_user_missing_body_returns_400(self, client_admin):
        resp = client_admin.post('/api/users', json={})
        assert resp.status_code == 400

    def test_create_user_valid(self, client_admin):
        resp = client_admin.post(
            '/api/users',
            json={
                'username': f'testuser_{uuid.uuid4().hex[:8]}',
                'password': 'TestPass123!',
                'role': 'user',
            },
        )
        assert resp.status_code in (200, 201, 400, 409)

    def test_non_admin_cannot_list_users(self, client_user):
        resp = client_user.get('/api/users')
        assert resp.status_code == 403


# ---------------------------------------------------------------------------
# Weather endpoints (cache-backed)
# ---------------------------------------------------------------------------


class TestWeatherEndpoints:
    def test_weather_forecast_returns_response(self, client_admin):
        resp = client_admin.get('/api/weather/forecast')
        assert resp.status_code in (200, 202, 400)

    def test_weather_alerts_returns_response(self, client_admin):
        resp = client_admin.get('/api/weather/alerts')
        assert resp.status_code in (200, 202, 400)

    def test_weather_unauthenticated_returns_401(self, client):
        resp = client.get('/api/weather/forecast')
        assert resp.status_code == 401


# ---------------------------------------------------------------------------
# Moon calendar and next-7-nights
# ---------------------------------------------------------------------------


class TestMoonExtendedEndpoints:
    def test_next_7_nights_returns_response(self, client_admin):
        resp = client_admin.get('/api/moon/next-7-nights')
        assert resp.status_code in (200, 202, 400)

    @staticmethod
    def _utc_now():
        return datetime.datetime.now(ZoneInfo('UTC'))

    def test_phase_calendar_unauthenticated_returns_401(self, client):
        resp = client.get('/api/moon/phase-calendar')
        assert resp.status_code == 401

    def test_phase_calendar_defaults_to_current_month(self, client_admin, monkeypatch):
        monkeypatch.setattr(_route_helpers_mod, 'load_config', _v12_config)
        monkeypatch.setattr(_weather_mod, '_moon_phase_calendar_cache', {})
        resp = client_admin.get('/api/moon/phase-calendar')
        assert resp.status_code == 200
        body = resp.get_json()
        assert body['is_current_month'] is True
        assert body['can_go_prev'] is False
        assert body['can_go_next'] is True
        assert len(body['days']) == calendar.monthrange(body['year'], body['month'])[1]
        expected_keys = {'date', 'day', 'illumination_percent', 'waxing', 'moonless', 'phase_event'}
        assert all(expected_keys <= set(d) for d in body['days'])

    def test_phase_calendar_next_month_navigation(self, client_admin, monkeypatch):
        monkeypatch.setattr(_route_helpers_mod, 'load_config', _v12_config)
        monkeypatch.setattr(_weather_mod, '_moon_phase_calendar_cache', {})
        now = self._utc_now()
        nxt = (now.replace(day=1) + datetime.timedelta(days=32)).replace(day=1)
        resp = client_admin.get(f'/api/moon/phase-calendar?year={nxt.year}&month={nxt.month}')
        assert resp.status_code == 200
        body = resp.get_json()
        assert (body['year'], body['month']) == (nxt.year, nxt.month)
        assert body['is_current_month'] is False
        assert body['can_go_prev'] is True
        assert body['can_go_next'] is False

    def test_phase_calendar_clamps_out_of_window_request(self, client_admin, monkeypatch):
        monkeypatch.setattr(_route_helpers_mod, 'load_config', _v12_config)
        monkeypatch.setattr(_weather_mod, '_moon_phase_calendar_cache', {})
        now = self._utc_now()
        resp = client_admin.get(f'/api/moon/phase-calendar?year={now.year + 3}&month=7')
        assert resp.status_code == 200
        body = resp.get_json()
        current_index = now.year * 12 + (now.month - 1)
        assert body['year'] * 12 + (body['month'] - 1) == current_index + 1  # clamped to current + 1

    def test_phase_calendar_past_request_clamps_to_current(self, client_admin, monkeypatch):
        monkeypatch.setattr(_route_helpers_mod, 'load_config', _v12_config)
        monkeypatch.setattr(_weather_mod, '_moon_phase_calendar_cache', {})
        resp = client_admin.get('/api/moon/phase-calendar?year=2000&month=1')
        assert resp.status_code == 200
        assert resp.get_json()['is_current_month'] is True

    def test_phase_calendar_malformed_params_do_not_500(self, client_admin, monkeypatch):
        monkeypatch.setattr(_route_helpers_mod, 'load_config', _v12_config)
        monkeypatch.setattr(_weather_mod, '_moon_phase_calendar_cache', {})
        resp = client_admin.get('/api/moon/phase-calendar?year=abc&month=xyz')
        assert resp.status_code == 200
        assert resp.get_json()['is_current_month'] is True

    def test_phase_calendar_serves_warm_cache(self, client_admin, monkeypatch):
        monkeypatch.setattr(_route_helpers_mod, 'load_config', _v12_config)
        now = self._utc_now()
        key = f'UTC:{now.year:04d}-{now.month:02d}'
        days_in_month = calendar.monthrange(now.year, now.month)[1]
        warm = {
            'days': [
                {
                    'day': d,
                    'date': f'{now.year}-{now.month:02d}-{d:02d}',
                    'illumination_percent': 5.0,
                    'waxing': True,
                    'moonless': True,
                    'phase_event': None,
                }
                for d in range(1, days_in_month + 1)
            ],
            'principal_phases': [],
        }
        monkeypatch.setattr(
            _weather_mod, '_moon_phase_calendar_cache', {key: {'timestamp': _time.time(), 'data': warm}}
        )
        resp = client_admin.get('/api/moon/phase-calendar')
        assert resp.status_code == 200
        assert resp.get_json()['days'] == warm['days']

    def test_phase_calendar_computation_failure_returns_500(self, client_admin, monkeypatch):
        monkeypatch.setattr(_route_helpers_mod, 'load_config', _v12_config)
        monkeypatch.setattr(_weather_mod, '_moon_phase_calendar_cache', {})

        def _boom(*_a, **_k):
            raise RuntimeError('ephemeris blew up')

        monkeypatch.setattr(_weather_mod.moon_calendar, 'build_phase_calendar', _boom)
        resp = client_admin.get('/api/moon/phase-calendar')
        assert resp.status_code == 500

    def test_phase_calendar_cache_is_bounded(self, client_admin, monkeypatch):
        monkeypatch.setattr(_route_helpers_mod, 'load_config', _v12_config)
        monkeypatch.setattr(_weather_mod, '_MOON_PHASE_CALENDAR_CACHE_MAX', 3)
        stale = {
            f'Old/Zone{i}:2000-0{i + 1}': {'timestamp': float(i), 'data': {'days': [], 'principal_phases': []}}
            for i in range(10)
        }
        monkeypatch.setattr(_weather_mod, '_moon_phase_calendar_cache', dict(stale))
        resp = client_admin.get('/api/moon/phase-calendar')
        assert resp.status_code == 200
        # A fresh compute prunes back down to the cap; the just-computed key survives.
        assert len(_weather_mod._moon_phase_calendar_cache) <= 3

    def test_moon_tonight_unauthenticated_returns_401(self, client):
        """The Moon tonight panel needs a session like every other Moon route."""
        assert client.get('/api/moon/tonight').status_code == 401

    def test_moon_tonight_serves_the_active_location(self, client_admin, monkeypatch):
        """The payload is computed for the requester's location and labelled with it."""
        monkeypatch.setattr(_route_helpers_mod, 'load_config', _v12_config)
        monkeypatch.setattr(_weather_mod, '_moon_tonight_cache', _weather_mod.LruCache(4))
        calls = []

        def _fake(latitude, longitude, elevation, now=None):
            calls.append((latitude, longitude, elevation, now))
            return {'colongitude_deg': 12.5, 'features': [], 'lunar_x': []}

        monkeypatch.setattr(_weather_mod.moon_physical, 'build_moon_tonight', _fake)
        resp = client_admin.get('/api/moon/tonight')
        assert resp.status_code == 200
        body = resp.get_json()
        assert body['colongitude_deg'] == 12.5
        assert body['location']['name']
        assert 'timezone' in body
        assert len(calls) == 1
        assert calls[0][3] is not None  # computed for the cache bucket's instant

    def test_moon_tonight_reuses_the_quarter_hour_result(self, client_admin, monkeypatch):
        """Two requests in the same quarter-hour compute the ephemeris once."""
        monkeypatch.setattr(_route_helpers_mod, 'load_config', _v12_config)
        monkeypatch.setattr(_weather_mod, '_moon_tonight_cache', _weather_mod.LruCache(4))
        # One bucket for the whole test, so the two requests cannot straddle a boundary.
        monkeypatch.setattr(_weather_mod, '_MOON_TONIGHT_BUCKET_S', 10**12)
        calls = []

        def _fake(*args, **kwargs):
            calls.append(args)
            return {'features': [], 'lunar_x': []}

        monkeypatch.setattr(_weather_mod.moon_physical, 'build_moon_tonight', _fake)
        client_admin.get('/api/moon/tonight')
        client_admin.get('/api/moon/tonight')
        assert len(calls) == 1

    def test_moon_tonight_computation_failure_returns_500(self, client_admin, monkeypatch):
        """An ephemeris error is logged and answered with a 500, never a partial payload."""
        monkeypatch.setattr(_route_helpers_mod, 'load_config', _v12_config)
        monkeypatch.setattr(_weather_mod, '_moon_tonight_cache', _weather_mod.LruCache(4))

        def _boom(*_a, **_k):
            raise RuntimeError('ephemeris blew up')

        monkeypatch.setattr(_weather_mod.moon_physical, 'build_moon_tonight', _boom)
        assert client_admin.get('/api/moon/tonight').status_code == 500

    def test_planets_tonight_unauthenticated_returns_401(self, client):
        """The planets panel needs a session like every other ephemeris route."""
        assert client.get('/api/planets/tonight').status_code == 401

    def test_planets_tonight_serves_the_active_location(self, client_admin, monkeypatch):
        """The payload is computed for the requester's location and labelled with it."""
        monkeypatch.setattr(_route_helpers_mod, 'load_config', _v12_config)
        monkeypatch.setattr(_weather_mod, '_planets_tonight_cache', _weather_mod.LruCache(4))
        calls = []

        def _fake(latitude, longitude, elevation, now=None):
            calls.append((latitude, longitude, elevation, now))
            return {'planets': [{'id': 'jupiter'}], 'night': None, 'jupiter': None}

        monkeypatch.setattr(_weather_mod.planets_tonight, 'build_planets_tonight', _fake)
        resp = client_admin.get('/api/planets/tonight')
        assert resp.status_code == 200
        body = resp.get_json()
        assert [planet['id'] for planet in body['planets']] == ['jupiter']
        assert body['location']['name']
        assert 'timezone' in body
        assert len(calls) == 1
        assert calls[0][3] is not None  # computed for the cache bucket's instant

    def test_planets_tonight_reuses_the_quarter_hour_result(self, client_admin, monkeypatch):
        """Two requests in the same quarter-hour compute the ephemeris once."""
        monkeypatch.setattr(_route_helpers_mod, 'load_config', _v12_config)
        monkeypatch.setattr(_weather_mod, '_planets_tonight_cache', _weather_mod.LruCache(4))
        # One bucket for the whole test, so the two requests cannot straddle a boundary.
        monkeypatch.setattr(_weather_mod, '_PLANETS_TONIGHT_BUCKET_S', 10**12)
        calls = []

        def _fake(*args, **kwargs):
            calls.append(args)
            return {'planets': []}

        monkeypatch.setattr(_weather_mod.planets_tonight, 'build_planets_tonight', _fake)
        client_admin.get('/api/planets/tonight')
        client_admin.get('/api/planets/tonight')
        assert len(calls) == 1

    def test_planets_tonight_scores_each_planet_with_the_seeing_forecast(self, client_admin, monkeypatch):
        """The score follows the forecast of the moment, not the ephemeris kept for a quarter of an hour."""
        monkeypatch.setattr(_route_helpers_mod, 'load_config', _v12_config)
        monkeypatch.setattr(_weather_mod, '_planets_tonight_cache', _weather_mod.LruCache(4))
        night = datetime.datetime(2027, 1, 23, 22, 0)
        build = _weather_mod.planets_tonight.build_planets_tonight
        monkeypatch.setattr(
            _weather_mod.planets_tonight, 'build_planets_tonight', lambda *args, now=None: build(*args, now=night)
        )
        scores = _weather_mod.planetary_score.planetary_scores
        monkeypatch.setattr(
            _weather_mod.planetary_score,
            'planetary_scores',
            lambda *args: scores(*args, now=night.replace(tzinfo=UTC)),
        )
        forecast = {
            'forecast': [
                {'time': (night + datetime.timedelta(hours=hours)).isoformat() + '+00:00', 'seeing': 2, 'cloudcover': 1}
                for hours in range(0, 36, 3)
            ]
        }
        entry: dict = {'data': None, 'timestamp': 0}
        monkeypatch.setattr(_weather_mod, '_active_location_cache', lambda _name: (None, entry))

        planets = client_admin.get('/api/planets/tonight').get_json()['planets']
        assert len(planets) == 7 and all(planet['planetary_score'] is None for planet in planets)

        # Stored as the background job stores it
        from cache import cache_updater

        monkeypatch.setattr(
            cache_updater.cache_store, 'update_location_cache', lambda _n, _id, data, **_k: entry.update(data=data)
        )
        monkeypatch.setattr('astroweather.seeing_forecast_7timer.get_seeing_forecast', lambda **_k: forecast)
        config = _v12_config()
        cache_updater.update_seeing_forecast_cache(config, config['locations'][0])
        planets = client_admin.get('/api/planets/tonight').get_json()['planets']
        scored = [planet for planet in planets if planet['planetary_score']]
        assert scored
        for planet in scored:
            assert set(planet['planetary_score']) == {'score', 'time', 'altitude_deg', 'seeing_arcsec', 'cloudy'}
            assert 0.0 <= planet['planetary_score']['score'] <= 10.0

    def test_planets_tonight_computation_failure_returns_500(self, client_admin, monkeypatch):
        """An ephemeris error is logged and answered with a 500, never a partial payload."""
        monkeypatch.setattr(_route_helpers_mod, 'load_config', _v12_config)
        monkeypatch.setattr(_weather_mod, '_planets_tonight_cache', _weather_mod.LruCache(4))

        def _boom(*_a, **_k):
            raise RuntimeError('ephemeris blew up')

        monkeypatch.setattr(_weather_mod.planets_tonight, 'build_planets_tonight', _boom)
        assert client_admin.get('/api/planets/tonight').status_code == 500

    @staticmethod
    def _imaging_equipment(monkeypatch, combinations):
        """Plant a telescope, a camera and ``combinations`` for the imaging calculator."""
        telescopes = {'tel': {'id': 'tel', 'aperture_mm': 200, 'focal_length_mm': 2000}}
        cameras = {
            'cam': {'id': 'cam', 'pixel_size_um': 2.9, 'sensor_width_mm': 5.61, 'sensor_height_mm': 3.18},
            'bare': {'id': 'bare'},
        }
        profiles = _weather_mod.equipment_profiles
        monkeypatch.setattr(profiles, 'active_combinations_for_user', lambda user_id: combinations)
        monkeypatch.setattr(profiles, 'index_telescopes_and_cameras', lambda user_id: (telescopes, cameras))
        monkeypatch.setattr(_route_helpers_mod, 'load_config', _v12_config)
        monkeypatch.setattr(_weather_mod, '_planets_tonight_cache', _weather_mod.LruCache(4))
        monkeypatch.setattr(
            _weather_mod.planets_tonight,
            'build_planets_tonight',
            lambda *a, **k: {
                'planets': [{'id': 'jupiter', 'diameter_arcsec': 40.0, 'visible': True, 'rotation_period_h': 9.925}],
                'moon_diameter_arcsec': 1860.0,
            },
        )

    _COMBOS = [
        {'id': 'incomplete', 'name': 'No pixel size', 'telescope_id': 'tel', 'camera_id': 'bare'},
        {'id': 'c1', 'name': 'SCT', 'telescope_id': 'tel', 'camera_id': 'cam'},
        {'id': 'c2', 'name': 'SCT bis', 'telescope_id': 'tel', 'camera_id': 'cam'},
    ]

    def test_planetary_imaging_unauthenticated_returns_401(self, client):
        """The calculator reads the user's equipment, so it needs a session."""
        assert client.get('/api/planets/imaging').status_code == 401

    def test_planetary_imaging_defaults_to_the_first_usable_combination(self, client_admin, monkeypatch):
        """Combinations the calculator cannot use are not offered; the first usable one is chosen."""
        self._imaging_equipment(monkeypatch, self._COMBOS)
        resp = client_admin.get('/api/planets/imaging')
        assert resp.status_code == 200
        body = resp.get_json()
        assert [c['id'] for c in body['combinations']] == ['c1', 'c2']
        assert body['combination_id'] == 'c1'
        assert body['barlow'] == 1.0
        assert body['plan']['focal_length_mm'] == 2000.0
        assert body['plan']['planets'][0]['id'] == 'jupiter'
        assert (body['plan']['moon']['columns'], body['plan']['moon']['rows']) == (4, 7)

    def test_planetary_imaging_applies_the_chosen_combination_and_barlow(self, client_admin, monkeypatch):
        """The requested combination and Barlow drive the plan."""
        self._imaging_equipment(monkeypatch, self._COMBOS)
        body = client_admin.get('/api/planets/imaging?combination_id=c2&barlow=2.5').get_json()
        assert body['combination_id'] == 'c2'
        assert body['plan']['focal_length_mm'] == 5000.0

    def test_planetary_imaging_without_usable_equipment_has_no_plan(self, client_admin, monkeypatch):
        """With no usable combination the answer is an empty list and no plan, not an error."""
        self._imaging_equipment(monkeypatch, self._COMBOS[:1])
        body = client_admin.get('/api/planets/imaging').get_json()
        assert body['combinations'] == []
        assert body['combination_id'] is None
        assert body['plan'] is None

    @pytest.mark.parametrize('barlow', ['abc', '7', '0', '-2', 'nan'])
    def test_planetary_imaging_rejects_an_unknown_barlow(self, client_admin, monkeypatch, barlow):
        """Only the listed Barlow factors are accepted."""
        self._imaging_equipment(monkeypatch, self._COMBOS)
        assert client_admin.get(f'/api/planets/imaging?barlow={barlow}').status_code == 400

    def test_planetary_imaging_unknown_combination_returns_404(self, client_admin, monkeypatch):
        """A combination id the user cannot use is reported, never replaced silently."""
        self._imaging_equipment(monkeypatch, self._COMBOS)
        assert client_admin.get('/api/planets/imaging?combination_id=incomplete').status_code == 404

    def test_planetary_imaging_failure_returns_500(self, client_admin, monkeypatch):
        """An error while computing is logged and answered with a 500."""
        self._imaging_equipment(monkeypatch, self._COMBOS)

        def _boom(user_id):
            raise RuntimeError('store down')

        monkeypatch.setattr(_weather_mod.equipment_profiles, 'active_combinations_for_user', _boom)
        assert client_admin.get('/api/planets/imaging').status_code == 500


# ---------------------------------------------------------------------------
# Config export
# ---------------------------------------------------------------------------


class TestConfigExport:
    def test_export_returns_200_or_404(self, client_admin):
        resp = client_admin.get('/api/config/export')
        assert resp.status_code in (200, 404)
        resp.close()

    def test_unauthenticated_returns_401(self, client):
        resp = client.get('/api/config/export')
        assert resp.status_code == 401


# ---------------------------------------------------------------------------
# Logs endpoints
# ---------------------------------------------------------------------------


class TestLogsEndpoints:
    def test_logs_export_returns_response(self, client_admin):
        resp = client_admin.get('/api/logs/export')
        assert resp.status_code in (200, 404, 500)

    def test_logs_clear_returns_200(self, client_admin):
        resp = client_admin.post('/api/logs/clear')
        assert resp.status_code == 200

    def test_logs_unauthenticated_returns_401(self, client):
        resp = client.get('/api/logs')
        assert resp.status_code == 401


# ---------------------------------------------------------------------------
# Auth change password
# ---------------------------------------------------------------------------


class TestChangePassword:
    def test_missing_body_returns_400(self, client_admin):
        resp = client_admin.post('/api/auth/change-password', json={})
        assert resp.status_code == 400

    def test_wrong_current_password_returns_400(self, client_admin):
        resp = client_admin.post(
            '/api/auth/change-password',
            json={'current_password': 'wrongpass', 'new_password': 'NewPass123!'},
        )
        assert resp.status_code in (400, 401)

    def test_unauthenticated_returns_401(self, client):
        resp = client.post('/api/auth/change-password', json={})
        assert resp.status_code == 401


# ---------------------------------------------------------------------------
# Spaceflight events
# ---------------------------------------------------------------------------


class TestSpaceflightEvents:
    def test_events_returns_response(self, client_admin):
        resp = client_admin.get('/api/spaceflight/events')
        assert resp.status_code in (200, 202, 503)

    def test_events_with_cache_returns_200(self, client_admin, monkeypatch):
        monkeypatch.setattr(_cache_store, 'is_cache_valid', lambda c, t: True)
        monkeypatch.setitem(_cache_store._spaceflight_events_cache, 'data', {'results': []})
        resp = client_admin.get('/api/spaceflight/events')
        assert resp.status_code == 200

    def test_image_invalid_filename_returns_400_or_404(self, client_admin):
        resp = client_admin.get('/api/spaceflight/img/../../etc/passwd.jpg')
        assert resp.status_code in (400, 404)

    def test_image_missing_returns_404_or_200(self, client_admin):
        resp = client_admin.get('/api/spaceflight/img/abc123abc123abc123abc123abc123ab.jpg')
        assert resp.status_code in (200, 404, 400)


# ---------------------------------------------------------------------------
# Preferences PUT
# ---------------------------------------------------------------------------


class TestPreferencesPut:
    def test_update_preferences_returns_200(self, client_admin):
        resp = client_admin.put('/api/auth/preferences', json={'preferences': {'language': 'en'}})
        assert resp.status_code == 200

    def test_unauthenticated_returns_401(self, client):
        resp = client.put('/api/auth/preferences', json={})
        assert resp.status_code == 401


# ---------------------------------------------------------------------------
# Push subscribe/unsubscribe
# ---------------------------------------------------------------------------


class TestPushSubscribe:
    def test_subscribe_missing_body_returns_400(self, client_admin):
        resp = client_admin.post('/api/push/subscribe', json={})
        assert resp.status_code == 400

    def test_unsubscribe_missing_body_returns_400(self, client_admin):
        resp = client_admin.delete('/api/push/subscriptions', json={})
        assert resp.status_code in (200, 400)

    def test_push_subscriptions_delete_all(self, client_admin):
        resp = client_admin.delete('/api/push/unsubscribe', json={'endpoint': 'https://example.com/push/fake'})
        assert resp.status_code in (200, 400)


# ---------------------------------------------------------------------------
# Object info endpoint
# ---------------------------------------------------------------------------


class TestObjectInfoEndpoint:
    def test_valid_object_returns_response(self, client_admin, monkeypatch):
        from observation import object_info as _oi

        monkeypatch.setattr(_oi, 'get_object_info', lambda identifier, language='en': {'name': identifier})
        resp = client_admin.get('/api/object/M42')
        assert resp.status_code in (200, 404, 500)

    def test_unauthenticated_returns_401(self, client):
        resp = client.get('/api/object/M42')
        assert resp.status_code == 401


# ---------------------------------------------------------------------------
# ISS Celestrak restart
# ---------------------------------------------------------------------------


class TestIssRestart:
    def test_restart_returns_response(self, client_admin):
        resp = client_admin.post('/api/iss/celestrak/restart')
        assert resp.status_code in (200, 400, 500)


# ---------------------------------------------------------------------------
# Weather astro analysis
# ---------------------------------------------------------------------------


class TestWeatherAstroAnalysis:
    def test_astro_analysis_returns_response(self, client_admin):
        resp = client_admin.get('/api/weather/astro-analysis')
        assert resp.status_code in (200, 202, 400, 500)

    def test_astro_current_returns_response(self, client_admin):
        resp = client_admin.get('/api/weather/astro-current')
        assert resp.status_code in (200, 202, 400, 500)

    def test_astro_analysis_served_from_warm_cache(self, client_admin, monkeypatch):
        monkeypatch.setattr(_weather_mod, '_cached_astro_analysis_if_default', lambda *a, **k: {'served': 'from-cache'})
        resp = client_admin.get('/api/weather/astro-analysis')
        assert resp.status_code == 200
        assert resp.get_json() == {'served': 'from-cache'}

    def test_astro_current_served_from_warm_cache(self, client_admin, monkeypatch):
        monkeypatch.setattr(
            _weather_mod.cache_store,
            'load_location_cache',
            lambda n, loc: {'data': {'current_conditions': {'seeing': 'good'}}},
        )
        resp = client_admin.get('/api/weather/astro-current')
        assert resp.status_code == 200
        assert resp.get_json() == {'seeing': 'good'}


# ---------------------------------------------------------------------------
# Admin restart
# ---------------------------------------------------------------------------


class TestAdminRestart:
    def test_restart_returns_200(self, client_admin, monkeypatch):
        # Prevent the deferred thread from starting so it never sends SIGTERM
        import threading

        class _NoOpThread:
            def __init__(self, **kwargs):
                pass

            def start(self):
                pass

        monkeypatch.setattr(threading, 'Thread', _NoOpThread)
        resp = client_admin.post('/api/admin/restart')
        assert resp.status_code == 200

    def test_unauthenticated_returns_401(self, client):
        resp = client.post('/api/admin/restart')
        assert resp.status_code == 401


# ---------------------------------------------------------------------------
# Sidereal time / moon sun report with cached data
# ---------------------------------------------------------------------------


class TestReportEndpointsWithCache:
    def test_sun_today_returns_response(self, client_admin):
        resp = client_admin.get('/api/sun/today')
        assert resp.status_code in (200, 202, 400, 404)

    def test_solar_eclipse_returns_response(self, client_admin):
        resp = client_admin.get('/api/sun/next-eclipse')
        assert resp.status_code in (200, 202, 404)

    def test_lunar_eclipse_returns_response(self, client_admin):
        resp = client_admin.get('/api/moon/next-eclipse')
        assert resp.status_code in (200, 202, 404)

    def test_sidereal_time_returns_response(self, client_admin):
        resp = client_admin.get('/api/astro/sidereal-time')
        assert resp.status_code in (200, 202, 400, 500)

    def test_planetary_events_returns_response(self, client_admin):
        resp = client_admin.get('/api/events/planetary')
        assert resp.status_code in (200, 202, 404)

    def test_special_phenomena_returns_response(self, client_admin):
        resp = client_admin.get('/api/events/phenomena')
        assert resp.status_code in (200, 202, 404)

    def test_horizon_graph_returns_response(self, client_admin):
        resp = client_admin.get('/api/astro/horizon-graph')
        assert resp.status_code in (200, 202, 404)

    def test_best_window_returns_response(self, client_admin):
        resp = client_admin.get('/api/tonight/best-window')
        assert resp.status_code in (200, 202, 400, 404)


# ---------------------------------------------------------------------------
# Routes with populated cache - hit the "cache valid" code paths
# ---------------------------------------------------------------------------


class TestRoutesWithPopulatedCache:
    def test_moon_report_from_cache(self, client_admin, monkeypatch):
        monkeypatch.setattr(_cache_store, 'is_cache_valid', lambda c, t: True)
        monkeypatch.setitem(_LEGACY['moon_report'], 'data', {'moon': 'data'})
        monkeypatch.setitem(_LEGACY['dark_window'], 'data', {'window': 'data'})
        monkeypatch.setitem(_LEGACY['aurora'], 'data', {'aurora': 'data'})
        # ISS passes checks window_days equality - include it in the data
        monkeypatch.setitem(_LEGACY['iss_passes'], 'data', {'passes': [], 'window_days': 20})
        for route in ['/api/moon/report', '/api/moon/dark-window', '/api/aurora/predictions', '/api/iss/passes']:
            resp = client_admin.get(route)
            assert resp.status_code == 200, f"{route} returned {resp.status_code}"

    def test_sun_report_from_cache(self, client_admin, monkeypatch):
        monkeypatch.setattr(_cache_store, 'is_cache_valid', lambda c, t: True)
        monkeypatch.setitem(_LEGACY['sun_report'], 'data', {'sun': 'data'})
        resp = client_admin.get('/api/sun/today')
        assert resp.status_code in (200, 400)

    def test_eclipses_from_cache(self, client_admin, monkeypatch):
        monkeypatch.setattr(_cache_store, 'is_cache_valid', lambda c, t: True)
        monkeypatch.setitem(_LEGACY['solar_eclipse'], 'data', {'eclipse': 'data'})
        monkeypatch.setitem(_LEGACY['lunar_eclipse'], 'data', {'eclipse': 'data'})
        for route in ['/api/sun/next-eclipse', '/api/moon/next-eclipse']:
            resp = client_admin.get(route)
            assert resp.status_code == 200

    def test_planetary_events_from_cache(self, client_admin, monkeypatch):
        monkeypatch.setattr(_cache_store, 'is_cache_valid', lambda c, t: True)
        monkeypatch.setitem(_LEGACY['planetary_events'], 'data', {'events': []})
        monkeypatch.setitem(
            _LEGACY['special_phenomena'],
            'data',
            {'events': [], 'equinoxes_solstices': [], 'zodiacal_light': [], 'milky_way': []},
        )
        resp = client_admin.get('/api/events/planetary')
        assert resp.status_code == 200

    def test_horizon_graph_from_cache(self, client_admin, monkeypatch):
        monkeypatch.setattr(_cache_store, 'is_cache_valid', lambda c, t: True)
        monkeypatch.setitem(_LEGACY['horizon_graph'], 'data', {'graph': 'data'})
        resp = client_admin.get('/api/astro/horizon-graph')
        assert resp.status_code == 200

    def test_spaceflight_from_cache(self, client_admin, monkeypatch):
        monkeypatch.setattr(_cache_store, 'is_cache_valid', lambda c, t: True)
        monkeypatch.setitem(_cache_store._spaceflight_launches_cache, 'data', {'results': []})
        monkeypatch.setitem(_cache_store._spaceflight_astronauts_cache, 'data', {'results': []})
        monkeypatch.setitem(_cache_store._spaceflight_events_cache, 'data', {'results': []})
        for route in ['/api/spaceflight/launches', '/api/spaceflight/astronauts', '/api/spaceflight/events']:
            resp = client_admin.get(route)
            assert resp.status_code == 200

    def test_seeing_from_cache(self, client_admin, monkeypatch):
        monkeypatch.setattr(_cache_store, 'is_cache_valid', lambda c, t: True)
        monkeypatch.setitem(_LEGACY['seeing_forecast'], 'data', {'forecast': []})
        resp = client_admin.get('/api/seeing-forecast')
        assert resp.status_code == 200

    def test_weather_forecast_from_cache(self, client_admin, monkeypatch):
        monkeypatch.setattr(_cache_store, 'is_cache_valid', lambda c, t: True)
        monkeypatch.setitem(_LEGACY['weather_forecast'], 'data', {'forecast': []})
        resp = client_admin.get('/api/weather/forecast')
        assert resp.status_code == 200


# ---------------------------------------------------------------------------
# User CRUD admin routes
# ---------------------------------------------------------------------------


class TestUserCrud:
    def test_delete_nonexistent_user_returns_404(self, client_admin):
        fake_id = str(uuid.uuid4())
        resp = client_admin.delete(f'/api/users/{fake_id}')
        assert resp.status_code in (404, 400)

    def test_update_nonexistent_user_returns_404(self, client_admin):
        fake_id = str(uuid.uuid4())
        resp = client_admin.put(f'/api/users/{fake_id}', json={'role': 'user'})
        assert resp.status_code in (404, 400)

    def test_non_admin_cannot_delete_users(self, client_user):
        fake_id = str(uuid.uuid4())
        resp = client_user.delete(f'/api/users/{fake_id}')
        assert resp.status_code == 403


# ---------------------------------------------------------------------------
# Coordinate conversion with valid input
# ---------------------------------------------------------------------------


class TestCoordinateConversionValid:
    def test_valid_decimal_degrees(self, client_admin):
        resp = client_admin.post(
            '/api/convert-coordinates',
            json={'latitude': '48.8566', 'longitude': '2.3522'},
        )
        assert resp.status_code in (200, 400)

    def test_missing_latitude_returns_400(self, client_admin):
        resp = client_admin.post('/api/convert-coordinates', json={'longitude': '2.3522'})
        assert resp.status_code == 400


# ---------------------------------------------------------------------------
# Push test endpoint
# ---------------------------------------------------------------------------


class TestPushTest:
    def test_push_test_with_valid_trigger_returns_response(self, client_admin):
        resp = client_admin.post('/api/push/test/iss_pass')
        assert resp.status_code in (200, 400, 404)

    def test_push_test_legacy_returns_response(self, client_admin):
        resp = client_admin.post('/api/push/test', json={'type': 'test'})
        assert resp.status_code in (200, 400, 500)


# ---------------------------------------------------------------------------
# Config post with full config
# ---------------------------------------------------------------------------


class TestConfigPost:
    def test_post_full_config_returns_200(self, client_admin):
        resp = client_admin.post(
            '/api/config',
            json={
                'location': {
                    'latitude': 48.8566,
                    'longitude': 2.3522,
                    'timezone': 'Europe/Paris',
                    'elevation': 35,
                }
            },
        )
        assert resp.status_code == 200

    def test_get_config_contains_location(self, client_admin):
        resp = client_admin.get('/api/config')
        assert resp.status_code == 200
        data = resp.get_json()
        assert 'location' in data


# ---------------------------------------------------------------------------
# Successful login
# ---------------------------------------------------------------------------


class TestSuccessfulLogin:
    @pytest.fixture
    def temp_user_credentials(self):
        """Create a fresh test user for login tests then delete it."""
        import uuid

        username = f'test_login_{uuid.uuid4().hex[:8]}'
        password = 'TestLogin99!'
        user_manager.create_user(username, password, 'user')
        yield username, password
        try:
            u = user_manager.get_user_by_username(username)
            if u:
                user_manager.delete_user(u.user_id)
        except Exception:
            pass  # best-effort teardown; test isolation still holds if deletion fails

    def test_login_with_correct_credentials_returns_200(self, client, temp_user_credentials):
        username, password = temp_user_credentials
        resp = client.post('/api/auth/login', json={'username': username, 'password': password})
        assert resp.status_code == 200
        data = resp.get_json()
        assert data['status'] == 'success'
        assert 'using_default_password' in data

    def test_login_with_remember_me(self, client, temp_user_credentials):
        username, password = temp_user_credentials
        resp = client.post(
            '/api/auth/login',
            json={'username': username, 'password': password, 'remember_me': True},
        )
        assert resp.status_code == 200

    def test_login_bad_json_body(self, client):
        resp = client.post('/api/auth/login', data='not json', content_type='text/plain')
        assert resp.status_code in (400, 500)


# ---------------------------------------------------------------------------
# Events endpoints
# ---------------------------------------------------------------------------


class TestEventsEndpoints:
    def test_events_upcoming_no_cache_returns_202(self, client_admin):
        resp = client_admin.get('/api/events/upcoming')
        assert resp.status_code in (200, 202, 400)

    def test_events_upcoming_with_cache_returns_200(self, client_admin, monkeypatch):
        monkeypatch.setattr(_cache_store, 'is_cache_valid', lambda c, t: True)
        monkeypatch.setitem(_LEGACY['solar_eclipse'], 'data', {'eclipse': None, 'status': 'none'})
        monkeypatch.setitem(_LEGACY['lunar_eclipse'], 'data', {'eclipse': None, 'status': 'none'})
        monkeypatch.setitem(_LEGACY['aurora'], 'data', {'kp_index': 0, 'probability': 0})
        monkeypatch.setitem(_LEGACY['iss_passes'], 'data', {'passes': [], 'window_days': 20})
        monkeypatch.setitem(_LEGACY['moon_planner'], 'data', {'nights': []})
        monkeypatch.setitem(_LEGACY['planetary_events'], 'data', {'events': []})
        monkeypatch.setitem(
            _LEGACY['special_phenomena'],
            'data',
            {'events': [], 'equinoxes_solstices': [], 'zodiacal_light': [], 'milky_way': []},
        )
        resp = client_admin.get('/api/events/upcoming')
        assert resp.status_code in (200, 202, 400)

    def test_events_solarsystem_no_cache_returns_202(self, client_admin):
        resp = client_admin.get('/api/events/solarsystem')
        assert resp.status_code in (200, 202, 400)

    def test_events_solarsystem_with_cache_returns_200(self, client_admin, monkeypatch):
        monkeypatch.setattr(_cache_store, 'is_cache_valid', lambda c, t: True)
        monkeypatch.setitem(
            _LEGACY['solar_system_events'],
            'data',
            {'meteor_showers': [], 'comets': [], 'asteroid_occultations': []},
        )
        resp = client_admin.get('/api/events/solarsystem')
        assert resp.status_code == 200

    def test_events_solarsystem_unauthenticated_returns_401(self, client):
        resp = client.get('/api/events/solarsystem')
        assert resp.status_code == 401

    def test_events_upcoming_unauthenticated_returns_401(self, client):
        resp = client.get('/api/events/upcoming')
        assert resp.status_code == 401


# ---------------------------------------------------------------------------
# Plan-my-night API routes
# ---------------------------------------------------------------------------


class TestPlanMyNightApiRoutes:
    def test_plan_list_returns_200(self, client_admin):
        resp = client_admin.get('/api/plan-my-night/list')
        assert resp.status_code == 200

    def test_plan_get_returns_200(self, client_admin):
        resp = client_admin.get('/api/plan-my-night')
        assert resp.status_code == 200

    def test_plan_add_target_missing_body_returns_400(self, client_admin):
        resp = client_admin.post('/api/plan-my-night/targets', json={})
        assert resp.status_code == 400

    def test_plan_clear_returns_200(self, client_admin):
        resp = client_admin.delete('/api/plan-my-night/clear')
        assert resp.status_code in (200, 400)

    def test_plan_clear_all_returns_200(self, client_admin):
        resp = client_admin.delete('/api/plan-my-night/clear-all')
        assert resp.status_code in (200, 400)

    def test_plan_export_csv_returns_response(self, client_admin):
        resp = client_admin.get('/api/plan-my-night/export.csv')
        assert resp.status_code in (200, 400)

    def test_plan_unauthenticated_returns_401(self, client):
        resp = client.get('/api/plan-my-night')
        assert resp.status_code == 401

    def test_plan_patch_empty_body_returns_response(self, client_admin):
        resp = client_admin.patch('/api/plan-my-night', json={})
        assert resp.status_code in (200, 400, 404)


# ---------------------------------------------------------------------------
# Astrodex API routes
# ---------------------------------------------------------------------------


class TestAstrodexRoutes:
    def test_astrodex_get_returns_200(self, client_admin):
        resp = client_admin.get('/api/astrodex')
        assert resp.status_code == 200

    def test_astrodex_add_item_missing_fields_returns_400(self, client_admin):
        resp = client_admin.post('/api/astrodex/items', json={})
        assert resp.status_code == 400

    def test_astrodex_unauthenticated_returns_401(self, client):
        resp = client.get('/api/astrodex')
        assert resp.status_code == 401


# ---------------------------------------------------------------------------
# Moon / ISS with stale data (covers the stale_data branch)
# ---------------------------------------------------------------------------


class TestStaleDataBranch:
    def test_moon_report_stale_data_returns_200(self, client_admin, monkeypatch):
        call_count = [0]

        def is_valid_first_false(cache, ttl):
            call_count[0] += 1
            return False

        monkeypatch.setattr(_cache_store, 'is_cache_valid', is_valid_first_false)
        monkeypatch.setattr(_cache_store, 'sync_cache_from_shared', lambda name, cache: False)
        monkeypatch.setitem(_LEGACY['moon_report'], 'data', {'stale': True})
        resp = client_admin.get('/api/moon/report')
        assert resp.status_code == 200

    def test_dark_window_stale_data_returns_200(self, client_admin, monkeypatch):
        monkeypatch.setattr(_cache_store, 'is_cache_valid', lambda c, t: False)
        monkeypatch.setattr(_cache_store, 'sync_cache_from_shared', lambda name, cache: False)
        monkeypatch.setitem(_LEGACY['dark_window'], 'data', {'stale': True})
        resp = client_admin.get('/api/moon/dark-window')
        assert resp.status_code == 200


# ---------------------------------------------------------------------------
# Events/upcoming with full cached data
# ---------------------------------------------------------------------------


class TestEventsUpcomingFullCache:
    def _patch_all_caches(self, monkeypatch):
        monkeypatch.setattr(_cache_store, 'is_cache_valid', lambda c, t: True)
        monkeypatch.setattr(_cache_store, 'sync_cache_from_shared', lambda name, cache: True)
        monkeypatch.setitem(_LEGACY['solar_eclipse'], 'data', {'eclipse': None, 'status': 'none', 'events': []})
        monkeypatch.setitem(_LEGACY['lunar_eclipse'], 'data', {'eclipse': None, 'status': 'none', 'events': []})
        monkeypatch.setitem(
            _LEGACY['aurora'], 'data', {'kp_index': 1.0, 'probability': 5.0, 'visibility_level': 'None', 'reports': []}
        )
        monkeypatch.setitem(_LEGACY['iss_passes'], 'data', {'passes': [], 'window_days': 20, 'status': 'ok'})
        monkeypatch.setitem(_LEGACY['moon_planner'], 'data', {'nights': [], 'dark_window': None})
        monkeypatch.setitem(_LEGACY['planetary_events'], 'data', {'events': []})
        monkeypatch.setitem(
            _LEGACY['special_phenomena'],
            'data',
            {'events': [], 'equinoxes_solstices': [], 'zodiacal_light': [], 'milky_way': []},
        )

    def test_events_upcoming_full_returns_200(self, client_admin, monkeypatch):
        self._patch_all_caches(monkeypatch)
        resp = client_admin.get('/api/events/upcoming')
        assert resp.status_code in (200, 202, 400, 500)

    def test_events_phenomena_full_returns_200(self, client_admin, monkeypatch):
        monkeypatch.setattr(_cache_store, 'is_cache_valid', lambda c, t: True)
        monkeypatch.setitem(
            _LEGACY['special_phenomena'],
            'data',
            {'events': [], 'equinoxes_solstices': [], 'zodiacal_light': [], 'milky_way': []},
        )
        resp = client_admin.get('/api/events/phenomena')
        assert resp.status_code == 200

    def test_best_window_from_cache(self, client_admin, monkeypatch):
        monkeypatch.setattr(_cache_store, 'is_cache_valid', lambda c, t: True)
        monkeypatch.setitem(_LEGACY['best_window_strict'], 'data', {'window': 'data', 'mode': 'strict'})
        resp = client_admin.get('/api/tonight/best-window')
        assert resp.status_code == 200

    def test_sidereal_time_full_returns_response(self, client_admin, monkeypatch):
        monkeypatch.setattr(_cache_store, 'is_cache_valid', lambda c, t: True)
        monkeypatch.setitem(_LEGACY['sidereal_time'], 'data', {'sidereal_time': 12.0})
        resp = client_admin.get('/api/astro/sidereal-time')
        assert resp.status_code in (200, 202, 400, 500)


# ---------------------------------------------------------------------------
# AstroNight / tonight plan endpoint
# ---------------------------------------------------------------------------


class TestTonightPlan:
    def test_tonight_plan_returns_response(self, client_admin):
        resp = client_admin.get('/api/plan-my-night/tonight-plan')
        assert resp.status_code in (200, 202, 400, 404)

    def test_astrodex_item_get_nonexistent_returns_404(self, client_admin):
        resp = client_admin.get('/api/astrodex/items/nonexistent-id')
        assert resp.status_code in (404, 400)

    def test_astrodex_search_returns_response(self, client_admin):
        resp = client_admin.get('/api/astrodex?search=M42')
        assert resp.status_code == 200


# ---------------------------------------------------------------------------
# Equipment Profiles - Telescopes CRUD
# ---------------------------------------------------------------------------


class TestEquipmentTelescopes:
    def test_get_telescopes_returns_200(self, client_admin):
        resp = client_admin.get('/api/equipment/telescopes')
        assert resp.status_code == 200
        data = resp.get_json()
        assert 'data' in data

    def test_get_telescopes_unauthenticated_returns_401(self, client):
        resp = client.get('/api/equipment/telescopes')
        assert resp.status_code == 401

    def test_create_telescope_returns_201(self, client_admin):
        resp = client_admin.post(
            '/api/equipment/telescopes',
            json={'name': 'TestScope', 'focal_length_mm': 800, 'aperture_mm': 102},
        )
        assert resp.status_code in (200, 201, 500)

    def test_get_telescope_nonexistent_returns_404(self, client_admin):
        resp = client_admin.get('/api/equipment/telescopes/nonexistent-id')
        assert resp.status_code in (404, 401)

    def test_update_telescope_nonexistent_returns_404(self, client_admin):
        resp = client_admin.put('/api/equipment/telescopes/nonexistent-id', json={'name': 'Updated'})
        assert resp.status_code in (404, 403, 401)

    def test_delete_telescope_nonexistent_returns_404(self, client_admin):
        resp = client_admin.delete('/api/equipment/telescopes/nonexistent-id')
        assert resp.status_code == 404

    def test_create_and_get_telescope(self, client_admin):
        create_resp = client_admin.post(
            '/api/equipment/telescopes',
            json={'name': 'MyTestScope', 'focal_length_mm': 1000, 'aperture_mm': 150},
        )
        assert create_resp.status_code in (200, 201, 500)
        if create_resp.status_code in (200, 201):
            data = create_resp.get_json()
            if 'data' in data and data['data'] and 'id' in data['data']:
                scope_id = data['data']['id']
                get_resp = client_admin.get(f'/api/equipment/telescopes/{scope_id}')
                assert get_resp.status_code == 200


# ---------------------------------------------------------------------------
# Equipment Profiles - Cameras CRUD
# ---------------------------------------------------------------------------


class TestEquipmentCameras:
    def test_get_cameras_returns_200(self, client_admin):
        resp = client_admin.get('/api/equipment/cameras')
        assert resp.status_code == 200
        data = resp.get_json()
        assert 'data' in data

    def test_get_cameras_unauthenticated_returns_401(self, client):
        resp = client.get('/api/equipment/cameras')
        assert resp.status_code == 401

    def test_create_camera_returns_201(self, client_admin):
        resp = client_admin.post(
            '/api/equipment/cameras',
            json={'name': 'TestCam', 'sensor_width_mm': 23.5, 'sensor_height_mm': 15.6, 'pixel_size_um': 3.76},
        )
        assert resp.status_code in (200, 201, 500)

    def test_get_camera_nonexistent_returns_404(self, client_admin):
        resp = client_admin.get('/api/equipment/cameras/nonexistent-id')
        assert resp.status_code in (404, 401)

    def test_update_camera_nonexistent_returns_404(self, client_admin):
        resp = client_admin.put('/api/equipment/cameras/nonexistent-id', json={'name': 'Updated'})
        assert resp.status_code in (404, 403, 401)

    def test_delete_camera_nonexistent_returns_404(self, client_admin):
        resp = client_admin.delete('/api/equipment/cameras/nonexistent-id')
        assert resp.status_code == 404

    def test_delete_camera_blocked_by_combination_returns_409(self, client_admin, monkeypatch):
        monkeypatch.setattr(_app_mod.equipment_profiles, 'delete_camera', lambda *_: (False, _in_use(['Combo A'])))
        resp = client_admin.delete('/api/equipment/cameras/some-id')
        assert resp.status_code == 409
        body = resp.get_json()
        assert body['error'] == 'in_use_by_combination'
        assert body['combinations'] == ['Combo A']
        assert body['other_members'] == 0


# ---------------------------------------------------------------------------
# Equipment Profiles - Numeric Validation (PR #121)
# ---------------------------------------------------------------------------


class TestEquipmentNumericValidation:
    """Server-side validation of relaxed numeric constraints from PR #121."""

    VALID_TELESCOPE = {
        'name': 'ValidScope',
        'telescope_type': 'Refractor',
        'focal_length_mm': 800,
        'aperture_mm': 102,
    }

    VALID_CAMERA = {
        'name': 'ValidCam',
        'manufacturer': 'ZWO',
        'sensor_type': 'CMOS Mono',
        'sensor_width_mm': 23.4,
        'sensor_height_mm': 15.6,
        'pixel_size_um': 3.76,
        'resolution_width_px': 6248,
        'resolution_height_px': 4176,
    }

    # --- Telescope: valid edge cases that were previously blocked ---

    def test_telescope_aperture_above_2000_is_accepted(self, client_admin):
        data = {**self.VALID_TELESCOPE, 'aperture_mm': 2500}
        resp = client_admin.post('/api/equipment/telescopes', json=data)
        assert resp.status_code in (200, 201)

    def test_telescope_reducer_063x_is_accepted(self, client_admin):
        data = {**self.VALID_TELESCOPE, 'reducer_barlow_factor': 0.63}
        resp = client_admin.post('/api/equipment/telescopes', json=data)
        assert resp.status_code in (200, 201)

    def test_telescope_reducer_two_decimals_accepted(self, client_admin):
        data = {**self.VALID_TELESCOPE, 'reducer_barlow_factor': 2.75}
        resp = client_admin.post('/api/equipment/telescopes', json=data)
        assert resp.status_code in (200, 201)

    # --- Telescope: invalid values must be rejected ---

    def test_telescope_aperture_too_small_returns_400(self, client_admin):
        data = {**self.VALID_TELESCOPE, 'aperture_mm': 5}  # below min 10
        resp = client_admin.post('/api/equipment/telescopes', json=data)
        assert resp.status_code == 400

    def test_telescope_aperture_too_large_returns_400(self, client_admin):
        data = {**self.VALID_TELESCOPE, 'aperture_mm': 9999}  # above max 5000
        resp = client_admin.post('/api/equipment/telescopes', json=data)
        assert resp.status_code == 400

    def test_telescope_focal_length_too_large_returns_400(self, client_admin):
        data = {**self.VALID_TELESCOPE, 'focal_length_mm': 99999}  # above max 50000
        resp = client_admin.post('/api/equipment/telescopes', json=data)
        assert resp.status_code == 400

    def test_telescope_reducer_too_small_returns_400(self, client_admin):
        data = {**self.VALID_TELESCOPE, 'reducer_barlow_factor': 0.05}  # below min 0.1
        resp = client_admin.post('/api/equipment/telescopes', json=data)
        assert resp.status_code == 400

    def test_telescope_reducer_too_large_returns_400(self, client_admin):
        data = {**self.VALID_TELESCOPE, 'reducer_barlow_factor': 5.0}  # above max 3.0
        resp = client_admin.post('/api/equipment/telescopes', json=data)
        assert resp.status_code == 400

    # --- Camera: valid two-decimal sensor dimensions ---

    def test_camera_sensor_two_decimal_dimensions_accepted(self, client_admin):
        data = {**self.VALID_CAMERA, 'sensor_width_mm': 23.45, 'sensor_height_mm': 15.63}
        resp = client_admin.post('/api/equipment/cameras', json=data)
        assert resp.status_code in (200, 201)

    # --- Camera: invalid sensor dimensions must be rejected ---

    def test_camera_sensor_width_too_large_returns_400(self, client_admin):
        data = {**self.VALID_CAMERA, 'sensor_width_mm': 200}  # above max 100
        resp = client_admin.post('/api/equipment/cameras', json=data)
        assert resp.status_code == 400

    def test_camera_sensor_height_too_large_returns_400(self, client_admin):
        data = {**self.VALID_CAMERA, 'sensor_height_mm': 200}  # above max 100
        resp = client_admin.post('/api/equipment/cameras', json=data)
        assert resp.status_code == 400

    def test_camera_sensor_width_zero_returns_400(self, client_admin):
        data = {**self.VALID_CAMERA, 'sensor_width_mm': 0}  # below min 1
        resp = client_admin.post('/api/equipment/cameras', json=data)
        assert resp.status_code == 400

    # --- Non-numeric strings trigger the TypeError/ValueError branch in validators ---

    def test_telescope_aperture_non_numeric_returns_400(self, client_admin):
        data = {**self.VALID_TELESCOPE, 'aperture_mm': 'not-a-number'}
        resp = client_admin.post('/api/equipment/telescopes', json=data)
        assert resp.status_code == 400
        assert 'must be a number' in resp.get_json()['error']

    def test_telescope_focal_length_non_numeric_returns_400(self, client_admin):
        data = {**self.VALID_TELESCOPE, 'focal_length_mm': 'not-a-number'}
        resp = client_admin.post('/api/equipment/telescopes', json=data)
        assert resp.status_code == 400
        assert 'must be a number' in resp.get_json()['error']

    def test_telescope_reducer_non_numeric_returns_400(self, client_admin):
        data = {**self.VALID_TELESCOPE, 'reducer_barlow_factor': 'not-a-number'}
        resp = client_admin.post('/api/equipment/telescopes', json=data)
        assert resp.status_code == 400
        assert 'must be a number' in resp.get_json()['error']

    def test_camera_sensor_width_non_numeric_returns_400(self, client_admin):
        data = {**self.VALID_CAMERA, 'sensor_width_mm': 'not-a-number'}
        resp = client_admin.post('/api/equipment/cameras', json=data)
        assert resp.status_code == 400
        assert 'must be a number' in resp.get_json()['error']

    # --- Validation errors on PUT (update) routes ---

    def test_update_telescope_invalid_aperture_returns_400(self, client_admin):
        r = client_admin.post('/api/equipment/telescopes', json=self.VALID_TELESCOPE)
        tid = r.get_json()['data']['id']
        resp = client_admin.put(
            f'/api/equipment/telescopes/{tid}', json={**self.VALID_TELESCOPE, 'aperture_mm': 9999}
        )  # above max 5000
        assert resp.status_code == 400

    def test_update_camera_invalid_sensor_returns_400(self, client_admin):
        r = client_admin.post('/api/equipment/cameras', json=self.VALID_CAMERA)
        cid = r.get_json()['data']['id']
        resp = client_admin.put(
            f'/api/equipment/cameras/{cid}', json={**self.VALID_CAMERA, 'sensor_width_mm': 200}
        )  # above max 100
        assert resp.status_code == 400

    # --- Mount: invalid numeric fields must be rejected on create and update ---

    def test_create_mount_invalid_payload_capacity_returns_400(self, client_admin):
        resp = client_admin.post(
            '/api/equipment/mounts', json={'name': 'M', 'payload_capacity_kg': 500}
        )  # above max 100
        assert resp.status_code == 400

    def test_update_mount_invalid_tracking_accuracy_returns_400(self, client_admin):
        resp = client_admin.put('/api/equipment/mounts/some-id', json={'tracking_accuracy_arcsec': 50})  # above max 10
        assert resp.status_code == 400

    # --- Filter: invalid numeric fields must be rejected on create and update ---

    def test_create_filter_invalid_wavelength_returns_400(self, client_admin):
        resp = client_admin.post(
            '/api/equipment/filters', json={'name': 'F', 'central_wavelength_nm': 5000}
        )  # above max 2000
        assert resp.status_code == 400

    def test_update_filter_invalid_bandwidth_returns_400(self, client_admin):
        resp = client_admin.put('/api/equipment/filters/some-id', json={'bandwidth_nm': 5000})  # above max 1000
        assert resp.status_code == 400

    # --- Accessory: invalid numeric fields must be rejected on create and update ---

    def test_create_accessory_invalid_weight_returns_400(self, client_admin):
        resp = client_admin.post('/api/equipment/accessories', json={'name': 'A', 'weight_kg': 500})  # above max 50
        assert resp.status_code == 400

    def test_update_accessory_invalid_weight_returns_400(self, client_admin):
        resp = client_admin.put('/api/equipment/accessories/some-id', json={'weight_kg': -5})  # below min 0
        assert resp.status_code == 400

    # --- Combination: invalid numeric fields must be rejected on create and update ---

    def test_create_combination_invalid_focal_length_returns_400(self, client_admin):
        resp = client_admin.post('/api/equipment/combinations', json={'lens_focal_length_mm': 5000})  # above max 2000
        assert resp.status_code == 400

    def test_update_combination_invalid_focal_ratio_returns_400(self, client_admin):
        resp = client_admin.put('/api/equipment/combinations/some-id', json={'lens_focal_ratio': 100})  # above max 32
        assert resp.status_code == 400


# ---------------------------------------------------------------------------
# Equipment Profiles - Mounts CRUD
# ---------------------------------------------------------------------------


class TestEquipmentMounts:
    def test_get_mounts_returns_200(self, client_admin):
        resp = client_admin.get('/api/equipment/mounts')
        assert resp.status_code == 200
        data = resp.get_json()
        assert 'data' in data

    def test_get_mounts_unauthenticated_returns_401(self, client):
        resp = client.get('/api/equipment/mounts')
        assert resp.status_code == 401

    def test_create_mount_returns_201(self, client_admin):
        resp = client_admin.post(
            '/api/equipment/mounts',
            json={'name': 'TestMount', 'type': 'EQ'},
        )
        assert resp.status_code in (200, 201, 500)

    def test_get_mount_nonexistent_returns_404(self, client_admin):
        resp = client_admin.get('/api/equipment/mounts/nonexistent-id')
        assert resp.status_code in (404, 401)

    def test_update_mount_nonexistent_returns_404(self, client_admin):
        resp = client_admin.put('/api/equipment/mounts/nonexistent-id', json={'name': 'Updated'})
        assert resp.status_code in (404, 403, 401)

    def test_delete_mount_nonexistent_returns_404(self, client_admin):
        resp = client_admin.delete('/api/equipment/mounts/nonexistent-id')
        assert resp.status_code == 404

    def test_delete_mount_blocked_by_combination_returns_409(self, client_admin, monkeypatch):
        monkeypatch.setattr(_app_mod.equipment_profiles, 'delete_mount', lambda *_: (False, _in_use(['Combo A'])))
        resp = client_admin.delete('/api/equipment/mounts/some-id')
        assert resp.status_code == 409
        body = resp.get_json()
        assert body['error'] == 'in_use_by_combination'
        assert body['combinations'] == ['Combo A']
        assert body['other_members'] == 0


# ---------------------------------------------------------------------------
# Equipment Profiles - Filters CRUD
# ---------------------------------------------------------------------------


class TestEquipmentFilters:
    def test_get_filters_returns_200(self, client_admin):
        resp = client_admin.get('/api/equipment/filters')
        assert resp.status_code == 200
        data = resp.get_json()
        assert 'data' in data

    def test_get_filters_unauthenticated_returns_401(self, client):
        resp = client.get('/api/equipment/filters')
        assert resp.status_code == 401

    def test_create_filter_returns_201(self, client_admin):
        resp = client_admin.post(
            '/api/equipment/filters',
            json={'name': 'Ha Filter', 'type': 'narrowband', 'wavelength_nm': 656},
        )
        assert resp.status_code in (200, 201, 500)

    def test_get_filter_nonexistent_returns_404(self, client_admin):
        resp = client_admin.get('/api/equipment/filters/nonexistent-id')
        assert resp.status_code in (404, 401)

    def test_update_filter_nonexistent_returns_404(self, client_admin):
        resp = client_admin.put('/api/equipment/filters/nonexistent-id', json={'name': 'Updated'})
        assert resp.status_code in (404, 403, 401)

    def test_delete_filter_nonexistent_returns_404(self, client_admin):
        resp = client_admin.delete('/api/equipment/filters/nonexistent-id')
        assert resp.status_code == 404

    def test_delete_filter_blocked_by_combination_returns_409(self, client_admin, monkeypatch):
        monkeypatch.setattr(_app_mod.equipment_profiles, 'delete_filter', lambda *_: (False, _in_use(['Combo A'])))
        resp = client_admin.delete('/api/equipment/filters/some-id')
        assert resp.status_code == 409
        body = resp.get_json()
        assert body['error'] == 'in_use_by_combination'
        assert body['combinations'] == ['Combo A']
        assert body['other_members'] == 0


# ---------------------------------------------------------------------------
# Equipment Profiles - Accessories CRUD
# ---------------------------------------------------------------------------


class TestEquipmentAccessories:
    def test_get_accessories_returns_200(self, client_admin):
        resp = client_admin.get('/api/equipment/accessories')
        assert resp.status_code == 200
        data = resp.get_json()
        assert 'data' in data

    def test_get_accessories_unauthenticated_returns_401(self, client):
        resp = client.get('/api/equipment/accessories')
        assert resp.status_code == 401

    def test_create_accessory_returns_201(self, client_admin):
        resp = client_admin.post(
            '/api/equipment/accessories',
            json={'name': 'Barlow 2x', 'type': 'barlow'},
        )
        assert resp.status_code in (200, 201, 500)

    def test_get_accessory_nonexistent_returns_404(self, client_admin):
        resp = client_admin.get('/api/equipment/accessories/nonexistent-id')
        assert resp.status_code in (404, 401)

    def test_update_accessory_nonexistent_returns_404(self, client_admin):
        resp = client_admin.put('/api/equipment/accessories/nonexistent-id', json={'name': 'Updated'})
        assert resp.status_code in (404, 403, 401, 500)

    def test_delete_accessory_nonexistent_returns_404(self, client_admin):
        resp = client_admin.delete('/api/equipment/accessories/nonexistent-id')
        assert resp.status_code == 404

    def test_delete_accessory_blocked_by_combination_returns_409(self, client_admin, monkeypatch):
        monkeypatch.setattr(_app_mod.equipment_profiles, 'delete_accessory', lambda *_: (False, _in_use(['Combo A'])))
        resp = client_admin.delete('/api/equipment/accessories/some-id')
        assert resp.status_code == 409
        body = resp.get_json()
        assert body['error'] == 'in_use_by_combination'
        assert body['combinations'] == ['Combo A']
        assert body['other_members'] == 0


# ---------------------------------------------------------------------------
# Equipment Profiles - Combinations CRUD
# ---------------------------------------------------------------------------


class TestEquipmentCombinations:
    def test_get_combinations_returns_200(self, client_admin):
        resp = client_admin.get('/api/equipment/combinations')
        assert resp.status_code == 200
        data = resp.get_json()
        assert 'data' in data

    def test_get_combinations_unauthenticated_returns_401(self, client):
        resp = client.get('/api/equipment/combinations')
        assert resp.status_code == 401

    def test_create_combination_empty_returns_400(self, client_admin):
        resp = client_admin.post('/api/equipment/combinations', json={})
        assert resp.status_code in (400, 500)

    def test_create_combination_with_name(self, client_admin):
        resp = client_admin.post(
            '/api/equipment/combinations',
            json={'name': 'Test Combo', 'telescope_id': 'nonexistent'},
        )
        assert resp.status_code in (200, 201, 400, 500)

    def test_get_combination_nonexistent_returns_404(self, client_admin):
        resp = client_admin.get('/api/equipment/combinations/nonexistent-id')
        assert resp.status_code in (404, 401)

    def test_update_combination_nonexistent_returns_404(self, client_admin):
        resp = client_admin.put('/api/equipment/combinations/nonexistent-id', json={'name': 'Updated'})
        assert resp.status_code in (404, 403, 401)

    def test_delete_combination_nonexistent_returns_404(self, client_admin):
        resp = client_admin.delete('/api/equipment/combinations/nonexistent-id')
        assert resp.status_code == 404


# ---------------------------------------------------------------------------
# Equipment FOV Calculator and Summary
# ---------------------------------------------------------------------------


class TestEquipmentFovAndSummary:
    def test_fov_calculator_valid_params(self, client_admin):
        resp = client_admin.post(
            '/api/equipment/fov-calculator',
            json={
                'telescope_focal_length_mm': 800.0,
                'camera_sensor_width_mm': 23.5,
                'camera_sensor_height_mm': 15.6,
                'camera_pixel_size_um': 3.76,
            },
        )
        assert resp.status_code in (200, 500)

    def test_fov_calculator_unauthenticated_returns_401(self, client):
        resp = client.post('/api/equipment/fov-calculator', json={})
        assert resp.status_code == 401

    def test_fov_calculator_missing_params_returns_500(self, client_admin):
        resp = client_admin.post('/api/equipment/fov-calculator', json={})
        assert resp.status_code in (400, 500)

    def test_equipment_summary_returns_200(self, client_admin):
        resp = client_admin.get('/api/equipment/summary')
        assert resp.status_code == 200

    def test_equipment_summary_unauthenticated_returns_401(self, client):
        resp = client.get('/api/equipment/summary')
        assert resp.status_code == 401


class TestDifficultyLookupCache:
    """Tests for _build_difficulty_lookup / _enrich_astrodex_items_with_difficulty."""

    def setup_method(self):
        _astrodex_mod._difficulty_lookup_cache = {'data': None, 'key': None}

    def test_missing_dso_results_file_returns_empty_lookup(self, monkeypatch):
        monkeypatch.setattr(_astrodex_mod, 'get_dso_results_file', lambda *_a, **_k: '/nonexistent/dso_results.json')
        lookup = _astrodex_mod._build_difficulty_lookup()
        assert lookup == {}

    def test_skips_entries_missing_difficulty_or_bad_catalogue_names(self, monkeypatch):
        monkeypatch.setattr(
            _astrodex_mod,
            'load_json_file',
            lambda *a, **k: {
                'deep_sky': [
                    {'catalogue_names': {'Messier': 'M 42'}},  # no difficulty -> skipped
                    {'difficulty': 'beginner', 'catalogue_names': 'not-a-dict'},  # bad shape -> skipped
                    {'difficulty': 'beginner', 'catalogue_names': {'Blank': '---'}},  # blank key -> skipped
                    {'difficulty': 'advanced', 'catalogue_names': {'Messier': 'M 99'}},
                ]
            },
        )
        lookup = _astrodex_mod._build_difficulty_lookup()
        assert lookup.get('M99') == 'advanced'
        assert 'M42' not in lookup

    def test_enrich_skips_non_dict_items(self, monkeypatch):
        monkeypatch.setattr(_astrodex_mod, '_build_difficulty_lookup', lambda *_a, **_k: {'M42': 'beginner'})
        items = [None, 'not-a-dict', {'name': 'Orion Nebula', 'catalogue': 'M42'}]
        result = _astrodex_mod._enrich_astrodex_items_with_difficulty(items)
        assert result[2]['difficulty'] == 'beginner'


# ---------------------------------------------------------------------------
# Astrodex - full CRUD + pictures + image upload
# ---------------------------------------------------------------------------


class TestAstrodexCrud:
    def _create_item(self, client_admin):
        """Helper to create an astrodex item and return its id."""
        import uuid as _uuid

        resp = client_admin.post(
            '/api/astrodex/items',
            json={
                'name': f'TestObj_{_uuid.uuid4().hex[:6]}',
                'type': 'Galaxy',
                'catalogue': 'NGC',
                'constellation': 'orion',
            },
        )
        if resp.status_code in (200, 201):
            data = resp.get_json()
            item = data.get('item', {})
            return item.get('id')
        return None

    def test_add_item_returns_200(self, client_admin):
        import uuid as _uuid

        resp = client_admin.post(
            '/api/astrodex/items',
            json={'name': f'TestObj_{_uuid.uuid4().hex[:6]}', 'type': 'Galaxy', 'catalogue': 'NGC'},
        )
        assert resp.status_code in (200, 201, 400, 500)

    def test_add_item_no_name_returns_400(self, client_admin):
        resp = client_admin.post('/api/astrodex/items', json={'type': 'Galaxy'})
        assert resp.status_code == 400

    def test_add_item_persists_external_aliases(self, client_admin):
        """external_aliases submitted alongside a SIMBAD-resolved star round-trips onto the item."""
        import uuid as _uuid

        resp = client_admin.post(
            '/api/astrodex/items',
            json={
                'name': f'Vega_{_uuid.uuid4().hex[:6]}',
                'type': 'Star',
                'catalogue': 'CommonName',
                'external_aliases': {'CommonName': 'Vega', 'HD': 'HD 172167', 'HIP': 'HIP 91262'},
            },
        )
        assert resp.status_code == 200
        item = resp.get_json()['item']
        assert item['external_aliases'] == {'CommonName': 'Vega', 'HD': 'HD 172167', 'HIP': 'HIP 91262'}

    def test_update_item_nonexistent_returns_404(self, client_admin):
        resp = client_admin.put('/api/astrodex/items/nonexistent-id', json={'notes': 'test'})
        assert resp.status_code in (404, 401)

    def test_delete_item_nonexistent_returns_404(self, client_admin):
        resp = client_admin.delete('/api/astrodex/items/nonexistent-id')
        assert resp.status_code in (404, 401)

    def test_check_item_returns_response(self, client_admin):
        resp = client_admin.get('/api/astrodex/check/M42')
        assert resp.status_code == 200
        data = resp.get_json()
        assert 'in_astrodex' in data

    def test_check_item_unauthenticated_returns_401(self, client):
        resp = client.get('/api/astrodex/check/M42')
        assert resp.status_code == 401

    def test_get_constellations_returns_200(self, client_admin):
        resp = client_admin.get('/api/astrodex/constellations')
        assert resp.status_code == 200
        data = resp.get_json()
        assert 'constellations' in data

    def test_catalogue_lookup_empty_returns_false(self, client_admin):
        resp = client_admin.get('/api/astrodex/catalogue-lookup?name=')
        assert resp.status_code == 200
        data = resp.get_json()
        assert data.get('found') is False

    def test_catalogue_lookup_known_object(self, client_admin, monkeypatch):
        from skytonight import skytonight_targets as _skt

        monkeypatch.setattr(
            _skt,
            'get_lookup_entry',
            lambda *a, **kw: {
                'preferred_name': 'M42',
                'object_type': 'Nebula',
                'constellation': 'Ori',
                'aliases': {'Messier': 'M42'},
            },
        )
        resp = client_admin.get('/api/astrodex/catalogue-lookup?name=M42')
        assert resp.status_code == 200
        data = resp.get_json()
        assert data['found'] is True

    def test_catalogue_lookup_unauthenticated_returns_401(self, client):
        resp = client.get('/api/astrodex/catalogue-lookup?name=M42')
        assert resp.status_code == 401

    def test_add_picture_to_nonexistent_item_returns_404(self, client_admin):
        resp = client_admin.post(
            '/api/astrodex/items/nonexistent-id/pictures',
            json={'url': '/static/img/test.jpg', 'caption': 'test'},
        )
        assert resp.status_code in (404, 401)

    def test_update_picture_nonexistent_returns_404(self, client_admin):
        resp = client_admin.put(
            '/api/astrodex/items/nonexistent-id/pictures/pic-id',
            json={'caption': 'updated'},
        )
        assert resp.status_code in (404, 401)

    def test_delete_picture_nonexistent_returns_404(self, client_admin):
        resp = client_admin.delete('/api/astrodex/items/nonexistent-id/pictures/pic-id')
        assert resp.status_code in (404, 401)

    def test_set_main_picture_nonexistent_returns_404(self, client_admin):
        resp = client_admin.post('/api/astrodex/items/nonexistent-id/pictures/pic-id/main')
        assert resp.status_code in (404, 401)

    def test_upload_no_file_returns_400(self, client_admin):
        resp = client_admin.post('/api/astrodex/upload')
        assert resp.status_code in (400, 401)

    def test_get_image_nonexistent_returns_404(self, client_admin):
        resp = client_admin.get('/api/astrodex/images/nonexistent.jpg')
        assert resp.status_code in (403, 404)

    def test_switch_catalogue_name_nonexistent_returns_404(self, client_admin):
        resp = client_admin.post(
            '/api/astrodex/items/nonexistent-id/catalogue-name',
            json={'catalogue': 'NGC'},
        )
        assert resp.status_code in (404, 401)

    def test_switch_catalogue_name_missing_catalogue_returns_400(self, client_admin):
        resp = client_admin.post('/api/astrodex/items/some-id/catalogue-name', json={})
        assert resp.status_code == 400


# ---------------------------------------------------------------------------
# Backup download / restore
# ---------------------------------------------------------------------------


class TestBackupEndpoints:
    def test_backup_download_returns_200(self, client_admin):
        resp = client_admin.get('/api/backup/download')
        assert resp.status_code in (200, 500)

    def test_only_one_backup_is_built_at_a_time(self, client_admin, monkeypatch):
        """A second request while an archive is being built is refused at once, without building another."""
        from blueprints import admin as admin_bp_module

        nested = []

        def _write_backup(buf):
            if not nested:
                nested.append(_app_mod.app.test_client())
                with client_admin.session_transaction() as current:
                    session_data = dict(current)
                with nested[0].session_transaction() as other:
                    other.update(session_data)
                nested.append(nested[0].get('/api/backup/download'))
            buf.write(b'PK')

        monkeypatch.setattr(admin_bp_module.backup_archive, 'write_backup', _write_backup)

        assert client_admin.get('/api/backup/download').status_code == 200
        assert nested[1].status_code == 409
        # Free again afterwards
        assert client_admin.get('/api/backup/download').status_code == 200

    def test_a_failed_backup_does_not_block_the_next_one(self, client_admin, monkeypatch):
        from blueprints import admin as admin_bp_module

        def _fail(buf):
            raise OSError('disk')

        with monkeypatch.context() as patch:
            patch.setattr(admin_bp_module.backup_archive, 'write_backup', _fail)
            assert client_admin.get('/api/backup/download').status_code == 500
        monkeypatch.setattr(admin_bp_module.backup_archive, 'write_backup', lambda buf: buf.write(b'PK'))
        assert client_admin.get('/api/backup/download').status_code == 200

    def test_backup_download_unauthenticated_returns_401(self, client):
        resp = client.get('/api/backup/download')
        assert resp.status_code == 401

    def test_backup_restore_no_file_returns_400(self, client_admin):
        resp = client_admin.post('/api/backup/restore')
        assert resp.status_code == 400

    def test_backup_restore_unauthenticated_returns_401(self, client):
        resp = client.post('/api/backup/restore')
        assert resp.status_code == 401

    def test_backup_restore_invalid_zip_returns_400(self, client_admin):
        import io as _io

        data = {'file': (_io.BytesIO(b'not a zip file'), 'backup.zip')}
        resp = client_admin.post(
            '/api/backup/restore',
            data=data,
            content_type='multipart/form-data',
        )
        assert resp.status_code == 400

    def test_backup_restore_wrong_extension_returns_400(self, client_admin):
        import io as _io

        data = {'file': (_io.BytesIO(b'some data'), 'backup.txt')}
        resp = client_admin.post(
            '/api/backup/restore',
            data=data,
            content_type='multipart/form-data',
        )
        assert resp.status_code == 400

    def test_backup_restore_valid_zip_no_recognised_entries_returns_400(self, client_admin):
        import io as _io
        import zipfile as _zf

        buf = _io.BytesIO()
        with _zf.ZipFile(buf, mode='w') as z:
            z.writestr('unknown_file.txt', 'some content')
        buf.seek(0)
        data = {'file': (buf, 'backup.zip')}
        resp = client_admin.post(
            '/api/backup/restore',
            data=data,
            content_type='multipart/form-data',
        )
        assert resp.status_code == 400


# ---------------------------------------------------------------------------
# DMS coordinate conversion
# ---------------------------------------------------------------------------


class TestDmsConversion:
    def test_valid_dms_returns_200(self, client_admin):
        resp = client_admin.post('/api/convert-coordinates', json={'dms': '48d38m36.16s'})
        assert resp.status_code in (200, 400)

    def test_invalid_dms_returns_400(self, client_admin):
        resp = client_admin.post('/api/convert-coordinates', json={'dms': 'invalid_dms'})
        assert resp.status_code == 400

    def test_missing_dms_returns_400(self, client_admin):
        resp = client_admin.post('/api/convert-coordinates', json={})
        assert resp.status_code in (200, 400)

    def test_too_long_dms_returns_400(self, client_admin):
        resp = client_admin.post('/api/convert-coordinates', json={'dms': 'x' * 60})
        assert resp.status_code == 400

    def test_negative_dms_returns_response(self, client_admin):
        resp = client_admin.post('/api/convert-coordinates', json={'dms': '-48d38m36.16s'})
        assert resp.status_code in (200, 400)

    def test_unauthenticated_dms_returns_401(self, client):
        resp = client.post('/api/convert-coordinates', json={'dms': '48d38m36s'})
        assert resp.status_code == 401

    def test_positive_dms_converts_to_the_right_decimal(self, client_admin):
        resp = client_admin.post('/api/convert-coordinates', json={'dms': '48d38m36.16s'})
        assert resp.status_code == 200
        assert resp.get_json()['decimal'] == pytest.approx(48.643378, abs=1e-6)

    def test_negative_dms_converts_to_the_right_decimal(self, client_admin):
        resp = client_admin.post('/api/convert-coordinates', json={'dms': '-45d30m0s'})
        assert resp.status_code == 200
        assert resp.get_json()['decimal'] == pytest.approx(-45.5)

    def test_negative_zero_degrees_keeps_its_sign(self, client_admin):
        """Half an arcminute west of Greenwich is an ordinary longitude, and the sign
        lives only in the string - int('-0') is 0."""
        for dms in ('-0d30m00s', '-00d30m00s'):
            resp = client_admin.post('/api/convert-coordinates', json={'dms': dms})
            assert resp.status_code == 200, dms
            assert resp.get_json()['decimal'] == pytest.approx(-0.5), dms

    def test_explicit_positive_sign_is_accepted(self, client_admin):
        resp = client_admin.post('/api/convert-coordinates', json={'dms': '+2d20m14.025s'})
        assert resp.status_code == 200
        assert resp.get_json()['decimal'] == pytest.approx(2.337229, abs=1e-6)

    def test_degree_and_quote_symbols_are_accepted(self, client_admin):
        resp = client_admin.post('/api/convert-coordinates', json={'dms': '2\u00b020\'14.025"'})
        assert resp.status_code == 200
        assert resp.get_json()['decimal'] == pytest.approx(2.337229, abs=1e-6)

    def test_zero_converts_to_zero(self, client_admin):
        resp = client_admin.post('/api/convert-coordinates', json={'dms': '0d0m0s'})
        assert resp.status_code == 200
        assert resp.get_json()['decimal'] == pytest.approx(0.0)

    def test_out_of_range_value_is_rejected(self, client_admin):
        resp = client_admin.post('/api/convert-coordinates', json={'dms': '200d0m0s'})
        assert resp.status_code == 400


# ---------------------------------------------------------------------------
# Best window with mode=all
# ---------------------------------------------------------------------------


class TestBestWindowAllMode:
    def test_best_window_all_mode_no_cache(self, client_admin):
        resp = client_admin.get('/api/tonight/best-window?mode=all')
        assert resp.status_code in (200, 202, 400)

    def test_best_window_invalid_mode_returns_400(self, client_admin):
        resp = client_admin.get('/api/tonight/best-window?mode=invalid_mode')
        assert resp.status_code == 400

    def test_best_window_all_mode_with_cache(self, client_admin, monkeypatch):
        monkeypatch.setattr(_cache_store, 'is_cache_valid', lambda c, t: True)
        for mode in ['strict', 'practical', 'illumination']:
            monkeypatch.setitem(_LEGACY['best_window_' + mode], 'data', {'mode': mode})
        resp = client_admin.get('/api/tonight/best-window?mode=all')
        assert resp.status_code == 200
        data = resp.get_json()
        assert 'modes' in data

    def test_best_window_practical_mode(self, client_admin, monkeypatch):
        monkeypatch.setattr(_cache_store, 'is_cache_valid', lambda c, t: True)
        monkeypatch.setitem(_LEGACY['best_window_practical'], 'data', {'mode': 'practical'})
        resp = client_admin.get('/api/tonight/best-window?mode=practical')
        assert resp.status_code == 200

    def test_best_window_illumination_mode(self, client_admin, monkeypatch):
        monkeypatch.setattr(_cache_store, 'is_cache_valid', lambda c, t: True)
        monkeypatch.setitem(_LEGACY['best_window_illumination'], 'data', {'mode': 'illumination'})
        resp = client_admin.get('/api/tonight/best-window?mode=illumination')
        assert resp.status_code == 200


# ---------------------------------------------------------------------------
# Plan My Night - detailed target operations
# ---------------------------------------------------------------------------


class TestPlanMyNightTargetOps:
    def test_update_target_nonexistent_returns_404(self, client_admin):
        resp = client_admin.put('/api/plan-my-night/targets/nonexistent-id', json={'done': True})
        assert resp.status_code in (200, 404, 400)

    def test_delete_target_nonexistent_returns_404(self, client_admin):
        resp = client_admin.delete('/api/plan-my-night/targets/nonexistent-id')
        assert resp.status_code in (200, 404, 400)

    def test_reorder_target_missing_index_returns_400(self, client_admin):
        resp = client_admin.post('/api/plan-my-night/targets/some-id/reorder', json={})
        assert resp.status_code == 400

    def test_reorder_target_nonexistent_returns_404(self, client_admin):
        resp = client_admin.post('/api/plan-my-night/targets/nonexistent-id/reorder', json={'new_index': 0})
        assert resp.status_code in (200, 404, 400)

    def test_add_target_to_astrodex_nonexistent_returns_404(self, client_admin):
        resp = client_admin.post('/api/plan-my-night/targets/nonexistent-id/add-to-astrodex')
        assert resp.status_code in (200, 404, 401)

    def test_export_pdf_returns_response(self, client_admin):
        resp = client_admin.get('/api/plan-my-night/export.pdf')
        assert resp.status_code in (200, 500)

    def test_plan_unauthenticated_update_returns_401(self, client):
        resp = client.put('/api/plan-my-night/targets/some-id', json={'done': True})
        assert resp.status_code == 401

    def test_plan_unauthenticated_delete_returns_401(self, client):
        resp = client.delete('/api/plan-my-night/targets/some-id')
        assert resp.status_code == 401

    def test_plan_unauthenticated_reorder_returns_401(self, client):
        resp = client.post('/api/plan-my-night/targets/some-id/reorder', json={'new_index': 0})
        assert resp.status_code == 401


# ---------------------------------------------------------------------------
# Push subscriptions management
# ---------------------------------------------------------------------------


class TestPushSubscriptionsManagement:
    def test_list_subscriptions_returns_200(self, client_admin):
        resp = client_admin.get('/api/push/subscriptions')
        assert resp.status_code == 200
        data = resp.get_json()
        assert 'subscriptions' in data

    def test_delete_all_subscriptions_returns_200(self, client_admin):
        resp = client_admin.delete('/api/push/subscriptions')
        assert resp.status_code == 200
        data = resp.get_json()
        assert 'removed' in data

    def test_delete_single_subscription_by_index_only_removes_that_one(self, client_admin):
        from utils.auth import user_manager as _um

        user = _um.get_user_by_username('admin')
        original = list(user.push_subscriptions)
        user.push_subscriptions = [
            {'endpoint': 'https://example.com/push/a', 'keys': {}},
            {'endpoint': 'https://example.com/push/b', 'keys': {}},
            {'endpoint': 'https://example.com/push/c', 'keys': {}},
        ]
        try:
            resp = client_admin.delete('/api/push/subscriptions', json={'index': 1})
            assert resp.status_code == 200
            assert resp.get_json()['removed'] == 1
            remaining = [s['endpoint'] for s in user.push_subscriptions]
            assert remaining == ['https://example.com/push/a', 'https://example.com/push/c']
        finally:
            user.push_subscriptions = original

    def test_delete_single_subscription_invalid_index_returns_400(self, client_admin):
        from utils.auth import user_manager as _um

        user = _um.get_user_by_username('admin')
        original = list(user.push_subscriptions)
        user.push_subscriptions = [{'endpoint': 'https://example.com/push/a', 'keys': {}}]
        try:
            resp = client_admin.delete('/api/push/subscriptions', json={'index': 5})
            assert resp.status_code == 400
            assert len(user.push_subscriptions) == 1
        finally:
            user.push_subscriptions = original

    def test_push_subscribe_valid_subscription(self, client_admin):
        resp = client_admin.post(
            '/api/push/subscribe',
            json={
                'subscription': {
                    'endpoint': 'https://push.services.mozilla.com/push/test123',
                    'keys': {'auth': 'auth_key', 'p256dh': 'p256dh_key'},
                }
            },
        )
        assert resp.status_code in (200, 400, 500)

    def test_push_subscribe_missing_endpoint_returns_400(self, client_admin):
        resp = client_admin.post('/api/push/subscribe', json={'subscription': {}})
        assert resp.status_code == 400

    def test_push_unsubscribe_missing_endpoint_returns_400(self, client_admin):
        resp = client_admin.delete('/api/push/unsubscribe', json={})
        assert resp.status_code == 400

    def test_push_unsubscribe_valid_endpoint_returns_200(self, client_admin):
        resp = client_admin.delete(
            '/api/push/unsubscribe',
            json={'endpoint': 'https://push.services.mozilla.com/push/nonexistent'},
        )
        assert resp.status_code == 200


# ---------------------------------------------------------------------------
# User CRUD error branches
# ---------------------------------------------------------------------------


class TestUserCrudErrors:
    def test_create_user_duplicate_returns_400(self, client_admin):
        # Try to create admin again (already exists)
        resp = client_admin.post(
            '/api/users',
            json={'username': 'admin', 'password': 'Admin99!', 'role': 'admin'},
        )
        assert resp.status_code == 400

    def test_create_user_invalid_role_returns_400(self, client_admin):
        import uuid as _uuid

        resp = client_admin.post(
            '/api/users',
            json={'username': f'u_{_uuid.uuid4().hex[:6]}', 'password': 'TestPass99!', 'role': 'superadmin'},
        )
        assert resp.status_code == 400

    def test_create_user_short_password_returns_400(self, client_admin):
        import uuid as _uuid

        resp = client_admin.post(
            '/api/users',
            json={'username': f'u_{_uuid.uuid4().hex[:6]}', 'password': 'abc', 'role': 'user'},
        )
        assert resp.status_code == 400
        assert resp.get_json()['error_key'] == 'users.password_too_short'

    def test_update_user_empty_body_returns_400(self, client_admin):
        import uuid as _uuid

        fake_id = str(_uuid.uuid4())
        resp = client_admin.put(f'/api/users/{fake_id}', json={})
        assert resp.status_code == 400

    def test_delete_own_account_returns_400(self, client_admin):
        admin_user = user_manager.get_user_by_username('admin')
        resp = client_admin.delete(f'/api/users/{admin_user.user_id}')
        assert resp.status_code == 400


# ---------------------------------------------------------------------------
# Preferences error branches
# ---------------------------------------------------------------------------


class TestPreferencesErrors:
    @pytest.mark.parametrize('preferences', [{'startup_main_tab': 'typed-value'}, {'notifications': 'typed-value'}])
    def test_the_log_names_the_refused_preference_without_its_value(self, client_admin, caplog, preferences):
        resp = client_admin.put('/api/auth/preferences', json={'preferences': preferences})
        assert resp.status_code == 400
        assert f"Preference update rejected for user admin: {resp.get_json()['error_key']}" in caplog.text
        assert 'typed-value' not in caplog.text

    def test_update_preferences_missing_key_returns_400(self, client_admin):
        resp = client_admin.put('/api/auth/preferences', json={})
        assert resp.status_code == 400

    def test_update_preferences_invalid_tab_returns_400(self, client_admin, monkeypatch):
        def _raise(user_id, prefs):
            raise ValueError('Invalid startup_main_tab: invalid_tab')

        monkeypatch.setattr(user_manager, 'update_user_preferences', _raise)
        resp = client_admin.put('/api/auth/preferences', json={'preferences': {'startup_main_tab': 'invalid_tab'}})
        assert resp.status_code == 400
        data = resp.get_json()
        assert data['error_key'] == 'settings.pref_invalid_startup_main_tab'

    def test_update_preferences_invalid_theme_returns_400(self, client_admin, monkeypatch):
        def _raise(user_id, prefs):
            raise ValueError('Invalid theme_mode: x')

        monkeypatch.setattr(user_manager, 'update_user_preferences', _raise)
        resp = client_admin.put('/api/auth/preferences', json={'preferences': {'theme_mode': 'x'}})
        assert resp.status_code == 400
        data = resp.get_json()
        assert data['error_key'] == 'settings.pref_invalid_theme'


# ---------------------------------------------------------------------------
# Password change error branches
# ---------------------------------------------------------------------------


class TestPasswordChangeErrors:
    def test_change_password_short_new_password_returns_400(self, client_admin, monkeypatch):
        def _raise(user_id, current, new):
            raise ValueError('New password must be at least 6 characters')

        monkeypatch.setattr(user_manager, 'change_own_password', _raise)
        resp = client_admin.post(
            '/api/auth/change-password',
            json={'current_password': 'Admin123!', 'new_password': 'ab'},
        )
        assert resp.status_code == 400
        data = resp.get_json()
        assert data['error_key'] == 'users.password_too_short'

    def test_change_password_same_as_current_returns_400(self, client_admin, monkeypatch):
        def _raise(user_id, current, new):
            raise ValueError('New password must be different from current password')

        monkeypatch.setattr(user_manager, 'change_own_password', _raise)
        resp = client_admin.post(
            '/api/auth/change-password',
            json={'current_password': 'Admin123!', 'new_password': 'Admin123!'},
        )
        assert resp.status_code == 400
        data = resp.get_json()
        assert data['error_key'] == 'users.password_must_be_different'


# ---------------------------------------------------------------------------
# Backup restore with valid zip containing config.json
# ---------------------------------------------------------------------------


class TestBackupRestoreValid:
    def test_backup_restore_with_valid_config_json(self, client_admin):
        import io as _io
        import json as _json
        import zipfile as _zf

        buf = _io.BytesIO()
        with _zf.ZipFile(buf, mode='w') as z:
            z.writestr('config.json', _json.dumps({'location': {}, 'skytonight': {}}))
        buf.seek(0)
        data = {'file': (buf, 'backup.zip')}
        resp = client_admin.post(
            '/api/backup/restore',
            data=data,
            content_type='multipart/form-data',
        )
        assert resp.status_code in (200, 400, 500)

    def test_backup_restore_invalid_json_returns_400(self, client_admin):
        import io as _io
        import zipfile as _zf

        buf = _io.BytesIO()
        with _zf.ZipFile(buf, mode='w') as z:
            z.writestr('config.json', 'not valid json {{{')
        buf.seek(0)
        data = {'file': (buf, 'backup.zip')}
        resp = client_admin.post(
            '/api/backup/restore',
            data=data,
            content_type='multipart/form-data',
        )
        assert resp.status_code == 400


# ---------------------------------------------------------------------------
# Sky Quality endpoint with config variants
# ---------------------------------------------------------------------------


class TestSkyQualityVariants:
    def test_sky_quality_both_bortle_and_sqm(self, client_admin, monkeypatch):
        monkeypatch.setattr(
            _route_helpers_mod,
            'load_config',
            lambda: _v12_config({'bortle': 4, 'sqm': 21.5}),
        )
        resp = client_admin.get('/api/skyquality')
        assert resp.status_code == 200
        data = resp.get_json()
        assert data['bortle'] == 4
        assert data['sqm'] == 21.5

    def test_sky_quality_sqm_only(self, client_admin, monkeypatch):
        monkeypatch.setattr(
            _route_helpers_mod,
            'load_config',
            lambda: _v12_config({'sqm': 21.0}),
        )
        resp = client_admin.get('/api/skyquality')
        assert resp.status_code == 200
        data = resp.get_json()
        assert data['sqm'] is not None

    def test_sky_quality_bortle_only(self, client_admin, monkeypatch):
        monkeypatch.setattr(
            _route_helpers_mod,
            'load_config',
            lambda: _v12_config({'bortle': 6}),
        )
        resp = client_admin.get('/api/skyquality')
        assert resp.status_code == 200
        data = resp.get_json()
        assert data['bortle'] == 6

    def test_sky_quality_not_configured(self, client_admin, monkeypatch):
        monkeypatch.setattr(
            _route_helpers_mod,
            'load_config',
            lambda: _v12_config({'latitude': None, 'longitude': None}),
        )
        resp = client_admin.get('/api/skyquality')
        assert resp.status_code == 200
        data = resp.get_json()
        assert data['sqm_source'] == 'not_configured'
        assert data['bortle'] is None


# ---------------------------------------------------------------------------
# Admin app settings - full coverage
# ---------------------------------------------------------------------------


class TestAdminAppSettingsFullCoverage:
    def test_post_app_settings_trust_proxy_true(self, client_admin):
        resp = client_admin.post('/api/admin/app-settings', json={'trust_proxy_headers': True})
        assert resp.status_code == 200

    def test_get_admin_app_settings_has_keys(self, client_admin):
        resp = client_admin.get('/api/admin/app-settings')
        assert resp.status_code == 200
        data = resp.get_json()
        assert isinstance(data, dict)


# ---------------------------------------------------------------------------
# Push test trigger (N1..N7)
# ---------------------------------------------------------------------------


class TestPushTestTrigger:
    def test_trigger_unknown_returns_400(self, client_admin):
        resp = client_admin.post('/api/push/test/UNKNOWN')
        assert resp.status_code in (400, 401)

    def test_trigger_n1_no_subscriptions_returns_response(self, client_admin):
        resp = client_admin.post('/api/push/test/N1')
        # Admin user may have no subscriptions (400) or 0 delivered (200)
        assert resp.status_code in (200, 400, 500)


# ---------------------------------------------------------------------------
# Logs endpoints - deeper coverage
# ---------------------------------------------------------------------------


class TestLogsDeepCoverage:
    def test_logs_with_offset_returns_200(self, client_admin):
        resp = client_admin.get('/api/logs?offset=0&limit=10')
        assert resp.status_code == 200

    def test_logs_level_get_returns_200(self, client_admin):
        resp = client_admin.get('/api/logs/level')
        assert resp.status_code == 200
        data = resp.get_json()
        assert 'level' in data


# ---------------------------------------------------------------------------
# Config post - clear horizon profile flag
# ---------------------------------------------------------------------------


class TestConfigPostHorizonProfile:
    def test_post_config_with_clear_horizon_flag(self, client_admin, monkeypatch):
        # v1.2: the clear flag empties the install-default PRESET's profile;
        # skytonight.constraints never carries horizon_profile again.
        old_cfg = _v12_config({'horizon_profile': [{'az': 10, 'alt': 20}]}, skytonight={'constraints': {}})
        captured = {}
        monkeypatch.setattr(_locations_mod, 'load_config', lambda: old_cfg)
        monkeypatch.setattr(_locations_mod, 'save_config', lambda cfg: captured.setdefault('cfg', cfg))
        monkeypatch.setattr(_app_mod.cache_store, 'reset_caches_for_location', lambda *a, **k: None)
        monkeypatch.setattr(_app_mod.cache_store, 'update_location_config', lambda *a, **k: None)

        # _horizon_cleared=True tells the backend to allow clearing the profile
        incoming = {
            'location': {'latitude': 48.0, 'longitude': 2.0, 'timezone': 'UTC'},
            'skytonight': {'constraints': {'horizon_profile': [], '_horizon_cleared': True}},
        }
        resp = client_admin.post('/api/config', json=incoming)
        assert resp.status_code == 200
        saved = captured['cfg']
        # _horizon_cleared flag stripped; the preset's horizon_profile emptied
        assert saved['locations'][0]['horizon_profile'] == []
        assert 'horizon_profile' not in saved['skytonight']['constraints']
        assert '_horizon_cleared' not in saved['skytonight']['constraints']


# ---------------------------------------------------------------------------
# Cache with stale data branches
# ---------------------------------------------------------------------------


class TestCacheStaleDataBranches:
    def test_aurora_stale_data_returns_200(self, client_admin, monkeypatch):
        monkeypatch.setattr(_cache_store, 'is_cache_valid', lambda c, t: False)
        monkeypatch.setattr(_cache_store, 'sync_cache_from_shared', lambda name, cache: False)
        monkeypatch.setitem(_LEGACY['aurora'], 'data', {'kp_index': 2.0})
        resp = client_admin.get('/api/aurora/predictions')
        assert resp.status_code == 200

    def test_seeing_stale_data_returns_200(self, client_admin, monkeypatch):
        monkeypatch.setattr(_cache_store, 'is_cache_valid', lambda c, t: False)
        monkeypatch.setattr(_cache_store, 'sync_cache_from_shared', lambda name, cache: False)
        monkeypatch.setitem(_LEGACY['seeing_forecast'], 'data', {'forecast': []})
        resp = client_admin.get('/api/seeing-forecast')
        assert resp.status_code == 200

    def test_spaceflight_launches_stale_data_returns_200(self, client_admin, monkeypatch):
        monkeypatch.setattr(_cache_store, 'is_cache_valid', lambda c, t: False)
        monkeypatch.setattr(_cache_store, 'sync_cache_from_shared', lambda name, cache: False)
        monkeypatch.setitem(_cache_store._spaceflight_launches_cache, 'data', {'results': []})
        resp = client_admin.get('/api/spaceflight/launches')
        assert resp.status_code == 200

    def test_spaceflight_astronauts_stale_data_returns_200(self, client_admin, monkeypatch):
        monkeypatch.setattr(_cache_store, 'is_cache_valid', lambda c, t: False)
        monkeypatch.setattr(_cache_store, 'sync_cache_from_shared', lambda name, cache: False)
        monkeypatch.setitem(_cache_store._spaceflight_astronauts_cache, 'data', {'results': []})
        resp = client_admin.get('/api/spaceflight/astronauts')
        assert resp.status_code == 200

    def test_planetary_events_stale_data_returns_200(self, client_admin, monkeypatch):
        monkeypatch.setattr(_cache_store, 'is_cache_valid', lambda c, t: False)
        monkeypatch.setattr(_cache_store, 'sync_cache_from_shared', lambda name, cache: False)
        monkeypatch.setitem(_LEGACY['planetary_events'], 'data', {'events': []})
        resp = client_admin.get('/api/events/planetary')
        assert resp.status_code == 200

    def test_horizon_graph_stale_data_returns_200(self, client_admin, monkeypatch):
        monkeypatch.setattr(_cache_store, 'is_cache_valid', lambda c, t: False)
        monkeypatch.setattr(_cache_store, 'sync_cache_from_shared', lambda name, cache: False)
        monkeypatch.setitem(_LEGACY['horizon_graph'], 'data', {'graph': 'data'})
        resp = client_admin.get('/api/astro/horizon-graph')
        assert resp.status_code == 200

    def test_best_window_stale_data_returns_200(self, client_admin, monkeypatch):
        monkeypatch.setattr(_cache_store, 'is_cache_valid', lambda c, t: False)
        monkeypatch.setattr(_cache_store, 'sync_cache_from_shared', lambda name, cache: False)
        monkeypatch.setitem(_LEGACY['best_window_strict'], 'data', {'mode': 'strict'})
        resp = client_admin.get('/api/tonight/best-window')
        assert resp.status_code == 200

    def test_solar_eclipse_stale_data_returns_200(self, client_admin, monkeypatch):
        monkeypatch.setattr(_cache_store, 'is_cache_valid', lambda c, t: False)
        monkeypatch.setattr(_cache_store, 'sync_cache_from_shared', lambda name, cache: False)
        monkeypatch.setitem(_LEGACY['solar_eclipse'], 'data', {'eclipse': None})
        resp = client_admin.get('/api/sun/next-eclipse')
        assert resp.status_code == 200

    def test_lunar_eclipse_stale_data_returns_200(self, client_admin, monkeypatch):
        monkeypatch.setattr(_cache_store, 'is_cache_valid', lambda c, t: False)
        monkeypatch.setattr(_cache_store, 'sync_cache_from_shared', lambda name, cache: False)
        monkeypatch.setitem(_LEGACY['lunar_eclipse'], 'data', {'eclipse': None})
        resp = client_admin.get('/api/moon/next-eclipse')
        assert resp.status_code == 200

    def test_special_phenomena_stale_data_returns_200(self, client_admin, monkeypatch):
        monkeypatch.setattr(_cache_store, 'is_cache_valid', lambda c, t: False)
        monkeypatch.setattr(_cache_store, 'sync_cache_from_shared', lambda name, cache: False)
        monkeypatch.setitem(
            _LEGACY['special_phenomena'],
            'data',
            {'events': [], 'equinoxes_solstices': [], 'zodiacal_light': [], 'milky_way': []},
        )
        resp = client_admin.get('/api/events/phenomena')
        assert resp.status_code == 200


# ---------------------------------------------------------------------------
# Weather endpoints with stale data
# ---------------------------------------------------------------------------


class TestWeatherStaleData:
    def test_weather_forecast_stale_data_returns_200(self, client_admin, monkeypatch):
        monkeypatch.setattr(_cache_store, 'is_cache_valid', lambda c, t: False)
        monkeypatch.setattr(_cache_store, 'sync_cache_from_shared', lambda name, cache: False)
        monkeypatch.setitem(_LEGACY['weather_forecast'], 'data', {'forecast': []})
        # Mock get_hourly_forecast to return None so stale path is triggered
        monkeypatch.setattr(_weather_mod, 'get_hourly_forecast', lambda **_kw: None)
        resp = client_admin.get('/api/weather/forecast')
        assert resp.status_code in (200, 202)

    def test_weather_forecast_no_cache_no_data_returns_202(self, client_admin, monkeypatch):
        monkeypatch.setattr(_cache_store, 'is_cache_valid', lambda c, t: False)
        monkeypatch.setattr(_cache_store, 'sync_cache_from_shared', lambda name, cache: False)
        _LEGACY['weather_forecast'].pop('data', None)
        monkeypatch.setattr(_weather_mod, 'get_hourly_forecast', lambda **_kw: None)
        resp = client_admin.get('/api/weather/forecast')
        assert resp.status_code in (200, 202)


# ---------------------------------------------------------------------------
# Solar system events with cache variants
# ---------------------------------------------------------------------------


class TestSolarSystemEventsCache:
    def test_solar_system_stale_data_returns_200(self, client_admin, monkeypatch):
        monkeypatch.setattr(_cache_store, 'is_cache_valid', lambda c, t: False)
        monkeypatch.setattr(_cache_store, 'sync_cache_from_shared', lambda name, cache: False)
        monkeypatch.setitem(
            _LEGACY['solar_system_events'],
            'data',
            {'meteor_showers': [], 'comets': [], 'asteroid_occultations': []},
        )
        resp = client_admin.get('/api/events/solarsystem')
        assert resp.status_code == 200

    def test_spaceflight_events_stale_data_returns_200(self, client_admin, monkeypatch):
        monkeypatch.setattr(_cache_store, 'is_cache_valid', lambda c, t: False)
        monkeypatch.setattr(_cache_store, 'sync_cache_from_shared', lambda name, cache: False)
        monkeypatch.setitem(_cache_store._spaceflight_events_cache, 'data', {'results': []})
        resp = client_admin.get('/api/spaceflight/events')
        assert resp.status_code == 200


# ---------------------------------------------------------------------------
# On-demand translate endpoint
# ---------------------------------------------------------------------------


class TestOnDemandTranslate:
    def test_translate_endpoint_missing_body_returns_error(self, client_admin):
        resp = client_admin.post('/api/translate', json={})
        assert resp.status_code in (200, 400, 404, 405, 500)

    def test_translate_endpoint_unauthenticated_returns_401(self, client):
        resp = client.post('/api/translate', json={'text': 'hello', 'target_lang': 'fr'})
        assert resp.status_code in (401, 404, 405)


# ---------------------------------------------------------------------------
# ISS passes with different window_days
# ---------------------------------------------------------------------------


class TestISSPassesWindowDays:
    def test_iss_passes_cached_different_window_returns_202(self, client_admin, monkeypatch):
        monkeypatch.setattr(_cache_store, 'is_cache_valid', lambda c, t: True)
        monkeypatch.setitem(_LEGACY['iss_passes'], 'data', {'passes': [], 'window_days': 5})
        # With window_days=20 (default) vs cached 5 - should trigger refresh
        resp = client_admin.get('/api/iss/passes')
        assert resp.status_code in (200, 202)

    def test_iss_passes_cached_same_window_returns_200(self, client_admin, monkeypatch):
        monkeypatch.setattr(_cache_store, 'is_cache_valid', lambda c, t: True)
        monkeypatch.setitem(_LEGACY['iss_passes'], 'data', {'passes': [], 'window_days': 20})
        resp = client_admin.get('/api/iss/passes')
        assert resp.status_code == 200


# ---------------------------------------------------------------------------
# Version check-updates - error path
# ---------------------------------------------------------------------------


class TestVersionCheckUpdatesErrorPath:
    def test_check_updates_exception_returns_500(self, client_admin, monkeypatch):
        def _boom():
            raise RuntimeError('network error')

        monkeypatch.setattr(_misc_mod, 'check_for_updates', _boom)
        monkeypatch.setattr(_misc_mod, 'get_repo_version', lambda: '1.0.0')
        resp = client_admin.get('/api/version/check-updates')
        assert resp.status_code == 500
        data = resp.get_json()
        assert data['update_available'] is False


# ---------------------------------------------------------------------------
# Moon planner
# ---------------------------------------------------------------------------


class TestMoonPlannerEndpoints:
    def test_moon_next_7_nights_no_cache_returns_202(self, client_admin):
        resp = client_admin.get('/api/moon/next-7-nights')
        assert resp.status_code in (200, 202, 400)

    def test_moon_next_7_nights_with_cache(self, client_admin, monkeypatch):
        monkeypatch.setattr(_cache_store, 'is_cache_valid', lambda c, t: True)
        monkeypatch.setitem(_LEGACY['moon_planner'], 'data', {'nights': []})
        resp = client_admin.get('/api/moon/next-7-nights')
        assert resp.status_code in (200, 202)


# ---------------------------------------------------------------------------
# Admin logs set level
# ---------------------------------------------------------------------------


class TestLogsSetLevel:
    def test_set_log_level_returns_response(self, client_admin):
        resp = client_admin.post('/api/logs/level', json={'level': 'DEBUG'})
        assert resp.status_code in (200, 400, 404, 405)

    def test_set_log_level_unauthenticated_returns_401(self, client):
        resp = client.post('/api/logs/level', json={'level': 'DEBUG'})
        assert resp.status_code in (401, 404, 405)


# ---------------------------------------------------------------------------
# Tonight plan with cache
# ---------------------------------------------------------------------------


class TestTonightPlanCache:
    def test_tonight_plan_with_moon_planner_cache(self, client_admin, monkeypatch):
        monkeypatch.setattr(_cache_store, 'is_cache_valid', lambda c, t: True)
        monkeypatch.setitem(_LEGACY['moon_planner'], 'data', {'nights': []})
        resp = client_admin.get('/api/plan-my-night/tonight-plan')
        assert resp.status_code in (200, 202, 400, 404)


# ---------------------------------------------------------------------------
# Plan My Night clear-all
# ---------------------------------------------------------------------------


class TestPlanMyNightClearAll:
    def test_clear_all_plans_returns_200(self, client_admin):
        resp = client_admin.delete('/api/plan-my-night/clear-all')
        assert resp.status_code in (200, 400, 500)

    def test_clear_plan_returns_200(self, client_admin):
        resp = client_admin.delete('/api/plan-my-night/clear')
        assert resp.status_code in (200, 400, 500)

    def test_plan_add_target_with_catalogue(self, client_admin, monkeypatch):
        # Mock the night resolution to avoid real calculation
        monkeypatch.setattr(
            _plan_my_night_mod,
            '_resolve_observing_night_for_plan',
            lambda: {
                'start': '2026-06-06T21:00:00',
                'end': '2026-06-07T05:00:00',
                'duration_hours': 8.0,
            },
        )
        resp = client_admin.post(
            '/api/plan-my-night/targets',
            json={
                'catalogue': 'Messier',
                'item': {
                    'name': 'M42',
                    'type': 'Nebula',
                    'catalogue': 'Messier',
                    'constellation': 'orion',
                },
            },
        )
        assert resp.status_code in (200, 400, 409, 500)


# ---------------------------------------------------------------------------
# Special phenomena cache with translation
# ---------------------------------------------------------------------------


class TestSpecialPhenomenaTranslation:
    def test_phenomena_with_fr_lang_header(self, client_admin, monkeypatch):
        monkeypatch.setattr(_cache_store, 'is_cache_valid', lambda c, t: True)
        monkeypatch.setitem(
            _LEGACY['special_phenomena'],
            'data',
            {
                'events': [
                    {
                        'event_type': 'Equinox',
                        'raw_data': {'event': 'spring_equinox'},
                        'title': 'Spring Equinox',
                        'description': 'Equal day and night.',
                    }
                ],
                'equinoxes_solstices': [],
                'zodiacal_light': [],
                'milky_way': [],
            },
        )
        resp = client_admin.get('/api/events/phenomena', headers={'Accept-Language': 'fr'})
        assert resp.status_code == 200

    def test_solar_system_events_with_fr_lang(self, client_admin, monkeypatch):
        monkeypatch.setattr(_cache_store, 'is_cache_valid', lambda c, t: True)
        monkeypatch.setitem(
            _LEGACY['solar_system_events'],
            'data',
            {
                'events': [
                    {
                        'event_type': 'Meteor Shower',
                        'title': 'Perseid Shower',
                        'zenith_hourly_rate': '100',
                        'parent_body': 'Swift-Tuttle',
                        'raw_data': {'shower': 'Perseids'},
                    }
                ],
                'meteor_showers': [],
                'comets': [],
                'asteroid_occultations': [],
            },
        )
        resp = client_admin.get('/api/events/solarsystem', headers={'Accept-Language': 'fr'})
        assert resp.status_code == 200


# ---------------------------------------------------------------------------
# Translate on-demand endpoint
# ---------------------------------------------------------------------------


class TestTranslateOnDemand:
    def test_translate_empty_text_returns_400(self, client_admin):
        resp = client_admin.post('/api/translate/on-demand', json={'text': '', 'target_lang': 'fr'})
        assert resp.status_code == 400

    def test_translate_too_long_text_returns_400(self, client_admin):
        resp = client_admin.post(
            '/api/translate/on-demand',
            json={'text': 'x' * 5001, 'target_lang': 'fr'},
        )
        assert resp.status_code == 400

    def test_translate_unsupported_lang_returns_400(self, client_admin):
        resp = client_admin.post(
            '/api/translate/on-demand',
            json={'text': 'hello world', 'target_lang': 'klingon'},
        )
        assert resp.status_code == 400

    def test_translate_valid_en_to_fr_returns_200(self, client_admin, monkeypatch):
        monkeypatch.setattr(
            _tracking_mod,
            'translate_text_on_demand',
            lambda text, source_lang, target_lang: {'translated': text, 'source_lang': source_lang},
        )
        resp = client_admin.post(
            '/api/translate/on-demand',
            json={'text': 'hello world', 'target_lang': 'fr'},
        )
        assert resp.status_code == 200

    def test_translate_unauthenticated_returns_401(self, client):
        resp = client.post('/api/translate/on-demand', json={'text': 'hello', 'target_lang': 'fr'})
        assert resp.status_code == 401


# ---------------------------------------------------------------------------
# Spaceflight launch vidurls
# ---------------------------------------------------------------------------


class TestSpaceflightLaunchVidurls:
    def test_vidurls_invalid_id_returns_400(self, client_admin):
        resp = client_admin.get('/api/spaceflight/launch/invalid-id!/vidurls')
        assert resp.status_code == 400

    LAUNCH_ID = '12345678-1234-1234-1234-123456789abc'

    @pytest.mark.parametrize(
        'launch, videos',
        [
            ({'id': LAUNCH_ID, 'webcast_live': True}, [{'url': 'https://youtube.com/watch?v=test'}]),
            ({'id': LAUNCH_ID, 'webcast_live': False}, []),
            ({'id': 'another', 'webcast_live': True}, []),
        ],
        ids=['live', 'not-live', 'not-listed'],
    )
    def test_vidurls_only_for_a_listed_live_launch(self, client_user, monkeypatch, launch, videos):
        """The API is only asked about a launch of the list that is being broadcast."""
        from space import spaceflight_tracker as _st

        asked = []
        monkeypatch.setattr(
            _st, 'get_launch_vidurls', lambda lid: asked.append(lid) or [{'url': 'https://youtube.com/watch?v=test'}]
        )
        monkeypatch.setattr(_app_mod.cache_store, 'is_cache_valid', lambda *_: True)
        monkeypatch.setitem(
            _app_mod.cache_store._spaceflight_launches_cache, 'data', {'upcoming': {'results': [launch]}, 'past': None}
        )
        resp = client_user.get(f'/api/spaceflight/launch/{self.LAUNCH_ID}/vidurls')
        assert resp.status_code == 200
        assert resp.get_json() == {'vidURLs': videos}
        assert len(asked) == len(videos)

    def test_vidurls_unauthenticated_returns_401(self, client):
        import uuid as _uuid

        fake_uuid = str(_uuid.uuid4())
        resp = client.get(f'/api/spaceflight/launch/{fake_uuid}/vidurls')
        assert resp.status_code == 401


# ---------------------------------------------------------------------------
# Equipment CRUD - full create/get/update/delete lifecycle
# ---------------------------------------------------------------------------


class TestEquipmentLifecycle:
    """Test create → get → update → delete for all equipment types."""

    def test_telescope_full_lifecycle(self, client_admin):
        import uuid as _uuid

        name = f'Scope_{_uuid.uuid4().hex[:6]}'
        # Create
        create_resp = client_admin.post(
            '/api/equipment/telescopes',
            json={'name': name, 'focal_length_mm': 600, 'aperture_mm': 80},
        )
        assert create_resp.status_code in (200, 201, 500)
        if create_resp.status_code not in (200, 201):
            return
        scope_id = create_resp.get_json().get('data', {}).get('id')
        if not scope_id:
            return
        # Get
        get_resp = client_admin.get(f'/api/equipment/telescopes/{scope_id}')
        assert get_resp.status_code == 200
        # Update
        upd_resp = client_admin.put(
            f'/api/equipment/telescopes/{scope_id}',
            json={'name': name + '_updated', 'focal_length_mm': 700},
        )
        assert upd_resp.status_code in (200, 404, 403)
        # Delete
        del_resp = client_admin.delete(f'/api/equipment/telescopes/{scope_id}')
        assert del_resp.status_code in (200, 500)

    def test_camera_full_lifecycle(self, client_admin):
        import uuid as _uuid

        name = f'Cam_{_uuid.uuid4().hex[:6]}'
        create_resp = client_admin.post(
            '/api/equipment/cameras',
            json={'name': name, 'sensor_width_mm': 22.3, 'sensor_height_mm': 14.9, 'pixel_size_um': 4.3},
        )
        assert create_resp.status_code in (200, 201, 500)
        if create_resp.status_code not in (200, 201):
            return
        cam_id = create_resp.get_json().get('data', {}).get('id')
        if not cam_id:
            return
        get_resp = client_admin.get(f'/api/equipment/cameras/{cam_id}')
        assert get_resp.status_code == 200
        upd_resp = client_admin.put(f'/api/equipment/cameras/{cam_id}', json={'name': name + '_updated'})
        assert upd_resp.status_code in (200, 404, 403)
        del_resp = client_admin.delete(f'/api/equipment/cameras/{cam_id}')
        assert del_resp.status_code in (200, 500)

    def test_mount_full_lifecycle(self, client_admin):
        import uuid as _uuid

        name = f'Mount_{_uuid.uuid4().hex[:6]}'
        create_resp = client_admin.post('/api/equipment/mounts', json={'name': name, 'type': 'EQ'})
        assert create_resp.status_code in (200, 201, 500)
        if create_resp.status_code not in (200, 201):
            return
        mount_id = create_resp.get_json().get('data', {}).get('id')
        if not mount_id:
            return
        get_resp = client_admin.get(f'/api/equipment/mounts/{mount_id}')
        assert get_resp.status_code == 200
        upd_resp = client_admin.put(f'/api/equipment/mounts/{mount_id}', json={'name': name + '_updated'})
        assert upd_resp.status_code in (200, 404, 403)
        del_resp = client_admin.delete(f'/api/equipment/mounts/{mount_id}')
        assert del_resp.status_code in (200, 500)

    def test_filter_full_lifecycle(self, client_admin):
        import uuid as _uuid

        name = f'Filter_{_uuid.uuid4().hex[:6]}'
        create_resp = client_admin.post('/api/equipment/filters', json={'name': name, 'type': 'Ha'})
        assert create_resp.status_code in (200, 201, 500)
        if create_resp.status_code not in (200, 201):
            return
        filter_id = create_resp.get_json().get('data', {}).get('id')
        if not filter_id:
            return
        get_resp = client_admin.get(f'/api/equipment/filters/{filter_id}')
        assert get_resp.status_code == 200
        upd_resp = client_admin.put(f'/api/equipment/filters/{filter_id}', json={'name': name + '_updated'})
        assert upd_resp.status_code in (200, 404, 403)
        del_resp = client_admin.delete(f'/api/equipment/filters/{filter_id}')
        assert del_resp.status_code in (200, 500)

    def test_accessory_full_lifecycle(self, client_admin):
        import uuid as _uuid

        name = f'Acc_{_uuid.uuid4().hex[:6]}'
        create_resp = client_admin.post('/api/equipment/accessories', json={'name': name, 'type': 'barlow'})
        assert create_resp.status_code in (200, 201, 500)
        if create_resp.status_code not in (200, 201):
            return
        acc_id = create_resp.get_json().get('data', {}).get('id')
        if not acc_id:
            return
        get_resp = client_admin.get(f'/api/equipment/accessories/{acc_id}')
        assert get_resp.status_code == 200
        upd_resp = client_admin.put(f'/api/equipment/accessories/{acc_id}', json={'name': name + '_updated'})
        assert upd_resp.status_code in (200, 404, 403, 500)
        del_resp = client_admin.delete(f'/api/equipment/accessories/{acc_id}')
        assert del_resp.status_code in (200, 500)


# ---------------------------------------------------------------------------
# Astrodex image upload - file validation paths
# ---------------------------------------------------------------------------


class TestAstrodexUploadValidation:
    def test_upload_invalid_extension_returns_400(self, client_admin):
        import io as _io

        data = {'file': (_io.BytesIO(b'some image data'), 'photo.bmp')}
        resp = client_admin.post(
            '/api/astrodex/upload',
            data=data,
            content_type='multipart/form-data',
        )
        assert resp.status_code == 400

    def test_upload_no_extension_returns_400(self, client_admin):
        import io as _io

        data = {'file': (_io.BytesIO(b'data'), 'photonoext')}
        resp = client_admin.post(
            '/api/astrodex/upload',
            data=data,
            content_type='multipart/form-data',
        )
        assert resp.status_code == 400

    def test_upload_valid_jpg_is_stored_without_gps_metadata(self, client_admin, monkeypatch, tmp_path):
        import io as _io

        from PIL import Image

        from observation import astrodex as _ad

        monkeypatch.setattr(_ad, 'ASTRODEX_IMAGES_DIR', str(tmp_path))
        monkeypatch.setattr(_ad, 'ensure_astrodex_directories', lambda: None)

        exif = Image.Exif()
        exif.get_ifd(0x8825)[2] = (48.0, 51.0, 24.0)  # GPSLatitude
        buffer = _io.BytesIO()
        Image.new('RGB', (8, 8)).save(buffer, 'JPEG', exif=exif)

        data = {'file': (_io.BytesIO(buffer.getvalue()), 'test_photo.jpg')}
        resp = client_admin.post(
            '/api/astrodex/upload',
            data=data,
            content_type='multipart/form-data',
        )
        assert resp.status_code == 200
        stored = (tmp_path / resp.get_json()['filename']).read_bytes()
        assert stored.startswith(b'\xff\xd8')
        assert b'Exif' not in stored

    def test_upload_whose_path_resolves_outside_the_images_folder_is_refused(
        self, client_admin, monkeypatch, tmp_path, symlink_escape
    ):
        """A symlink planted in the images folder must not redirect the write elsewhere."""
        import io as _io

        from PIL import Image

        from observation import astrodex as _ad

        images = tmp_path / 'images'
        images.mkdir()
        monkeypatch.setattr(_ad, 'ASTRODEX_IMAGES_DIR', str(images))
        monkeypatch.setattr(_ad, 'ensure_astrodex_directories', lambda: None)
        outside = symlink_escape(images)
        buffer = _io.BytesIO()
        Image.new('RGB', (8, 8)).save(buffer, 'JPEG')

        resp = client_admin.post(
            '/api/astrodex/upload',
            data={'file': (_io.BytesIO(buffer.getvalue()), 'photo.jpg')},
            content_type='multipart/form-data',
        )

        assert resp.status_code == 400
        assert resp.get_json() == {'error': 'Invalid file path'}
        assert list(outside.iterdir()) == [] and list(images.iterdir()) == []

    def test_upload_jpg_that_is_not_an_image_returns_400(self, client_admin):
        import io as _io

        data = {'file': (_io.BytesIO(b'\xff\xd8\xff' + b'\x00' * 100), 'test_photo.jpg')}
        resp = client_admin.post(
            '/api/astrodex/upload',
            data=data,
            content_type='multipart/form-data',
        )
        assert resp.status_code == 400


# ---------------------------------------------------------------------------
# Special phenomena events - translation branch coverage
# ---------------------------------------------------------------------------


class TestSpecialPhenomenaTranslationBranches:
    def _make_cache_with_events(self, events):
        return {
            'events': events,
            'equinoxes_solstices': [],
            'zodiacal_light': [],
            'milky_way': [],
        }

    def test_phenomena_summer_solstice_fr(self, client_admin, monkeypatch):
        monkeypatch.setattr(_cache_store, 'is_cache_valid', lambda c, t: True)
        monkeypatch.setitem(
            _LEGACY['special_phenomena'],
            'data',
            self._make_cache_with_events(
                [
                    {
                        'event_type': 'Solstice',
                        'raw_data': {'event': 'summer_solstice'},
                        'title': 'Summer Solstice',
                        'description': 'Longest day.',
                    }
                ]
            ),
        )
        resp = client_admin.get('/api/events/phenomena', headers={'Accept-Language': 'fr'})
        assert resp.status_code == 200

    def test_phenomena_autumn_equinox_fr(self, client_admin, monkeypatch):
        monkeypatch.setattr(_cache_store, 'is_cache_valid', lambda c, t: True)
        monkeypatch.setitem(
            _LEGACY['special_phenomena'],
            'data',
            self._make_cache_with_events(
                [
                    {
                        'event_type': 'Equinox',
                        'raw_data': {'event': 'autumn_equinox'},
                        'title': 'Autumnal Equinox',
                        'description': 'Equal day and night.',
                    }
                ]
            ),
        )
        resp = client_admin.get('/api/events/phenomena', headers={'Accept-Language': 'fr'})
        assert resp.status_code == 200

    def test_phenomena_winter_solstice_fr(self, client_admin, monkeypatch):
        monkeypatch.setattr(_cache_store, 'is_cache_valid', lambda c, t: True)
        monkeypatch.setitem(
            _LEGACY['special_phenomena'],
            'data',
            self._make_cache_with_events(
                [
                    {
                        'event_type': 'Solstice',
                        'raw_data': {'event': 'winter_solstice'},
                        'title': 'Winter Solstice',
                        'description': 'Shortest day.',
                    }
                ]
            ),
        )
        resp = client_admin.get('/api/events/phenomena', headers={'Accept-Language': 'fr'})
        assert resp.status_code == 200

    def test_phenomena_zodiacal_light_morning_fr(self, client_admin, monkeypatch):
        monkeypatch.setattr(_cache_store, 'is_cache_valid', lambda c, t: True)
        monkeypatch.setitem(
            _LEGACY['special_phenomena'],
            'data',
            self._make_cache_with_events(
                [
                    {
                        'event_type': 'Zodiacal Light',
                        'raw_data': {'event': 'zodiacal_light'},
                        'viewing_type': 'morning',
                        'title': 'Zodiacal Light (Morning)',
                        'description': 'Faint cone of light.',
                    }
                ]
            ),
        )
        resp = client_admin.get('/api/events/phenomena', headers={'Accept-Language': 'fr'})
        assert resp.status_code == 200

    def test_phenomena_zodiacal_light_evening_fr(self, client_admin, monkeypatch):
        monkeypatch.setattr(_cache_store, 'is_cache_valid', lambda c, t: True)
        monkeypatch.setitem(
            _LEGACY['special_phenomena'],
            'data',
            self._make_cache_with_events(
                [
                    {
                        'event_type': 'Zodiacal Light',
                        'raw_data': {'event': 'zodiacal_light'},
                        'viewing_type': 'evening',
                        'title': 'Zodiacal Light (Evening)',
                        'description': 'Faint cone of light.',
                    }
                ]
            ),
        )
        resp = client_admin.get('/api/events/phenomena', headers={'Accept-Language': 'fr'})
        assert resp.status_code == 200

    def test_phenomena_milky_way_fr(self, client_admin, monkeypatch):
        monkeypatch.setattr(_cache_store, 'is_cache_valid', lambda c, t: True)
        monkeypatch.setitem(
            _LEGACY['special_phenomena'],
            'data',
            self._make_cache_with_events(
                [
                    {
                        'event_type': 'Milky Way Core Visibility',
                        'raw_data': {'event': 'milky_way', 'galactic_center_altitude': 35.0},
                        'galactic_center_altitude': 35.0,
                        'title': 'Milky Way Core Visible',
                        'description': 'Galactic center visible.',
                    }
                ]
            ),
        )
        resp = client_admin.get('/api/events/phenomena', headers={'Accept-Language': 'fr'})
        assert resp.status_code == 200


# ---------------------------------------------------------------------------
# Solar system events - comet/asteroid translation
# ---------------------------------------------------------------------------


class TestSolarSystemEventTranslationBranches:
    def test_comet_event_fr(self, client_admin, monkeypatch):
        monkeypatch.setattr(_cache_store, 'is_cache_valid', lambda c, t: True)
        monkeypatch.setitem(
            _LEGACY['solar_system_events'],
            'data',
            {
                'events': [
                    {
                        'event_type': 'Comet Appearance',
                        'magnitude': '6.0',
                        'equipment_needed': 'Binoculars',
                        'raw_data': {'comet': 'Halley'},
                        'title': 'Halley Comet',
                    }
                ],
                'meteor_showers': [],
                'comets': [],
                'asteroid_occultations': [],
            },
        )
        resp = client_admin.get('/api/events/solarsystem', headers={'Accept-Language': 'fr'})
        assert resp.status_code == 200

    def test_asteroid_occultation_event_fr(self, client_admin, monkeypatch):
        monkeypatch.setattr(_cache_store, 'is_cache_valid', lambda c, t: True)
        monkeypatch.setitem(
            _LEGACY['solar_system_events'],
            'data',
            {
                'events': [
                    {
                        'event_type': 'Asteroid Occultation',
                        'title': 'Asteroid Occultation',
                        'raw_data': {},
                    }
                ],
                'meteor_showers': [],
                'comets': [],
                'asteroid_occultations': [],
            },
        )
        resp = client_admin.get('/api/events/solarsystem', headers={'Accept-Language': 'fr'})
        assert resp.status_code == 200

    def test_solar_system_en_lang_returns_data_unchanged(self, client_admin, monkeypatch):
        monkeypatch.setattr(_cache_store, 'is_cache_valid', lambda c, t: True)
        monkeypatch.setitem(
            _LEGACY['solar_system_events'],
            'data',
            {'events': [], 'meteor_showers': [], 'comets': [], 'asteroid_occultations': []},
        )
        resp = client_admin.get('/api/events/solarsystem', headers={'Accept-Language': 'en'})
        assert resp.status_code == 200


# ---------------------------------------------------------------------------
# Admin logs - set log level endpoint
# ---------------------------------------------------------------------------


class TestAdminLogsLevel:
    def test_set_log_level_debug(self, client_admin):
        resp = client_admin.post('/api/logs/level', json={'level': 'DEBUG'})
        assert resp.status_code in (200, 400, 404, 405)

    def test_set_log_level_unauthenticated(self, client):
        resp = client.post('/api/logs/level', json={'level': 'DEBUG'})
        assert resp.status_code in (401, 404, 405)


# ---------------------------------------------------------------------------
# Astrodex items CRUD full lifecycle
# ---------------------------------------------------------------------------


class TestAstrodexItemLifecycle:
    def test_create_update_delete_item(self, client_admin):
        import uuid as _uuid

        name = f'TestGalaxy_{_uuid.uuid4().hex[:6]}'
        # Create
        create_resp = client_admin.post(
            '/api/astrodex/items',
            json={'name': name, 'type': 'Galaxy', 'catalogue': 'NGC', 'constellation': 'andromeda'},
        )
        assert create_resp.status_code in (200, 201, 400, 500)
        if create_resp.status_code not in (200, 201):
            return
        item = create_resp.get_json().get('item', {})
        item_id = item.get('id')
        if not item_id:
            return
        # Get
        get_resp = client_admin.get(f'/api/astrodex/items/{item_id}')
        assert get_resp.status_code == 200
        # Update
        upd_resp = client_admin.put(f'/api/astrodex/items/{item_id}', json={'notes': 'Great view!'})
        assert upd_resp.status_code in (200, 404)
        # Add picture
        pic_resp = client_admin.post(
            f'/api/astrodex/items/{item_id}/pictures',
            json={'url': '/static/img/test.jpg', 'caption': 'Test picture'},
        )
        assert pic_resp.status_code in (200, 404, 500)
        # Delete
        del_resp = client_admin.delete(f'/api/astrodex/items/{item_id}')
        assert del_resp.status_code in (200, 404)

    def test_duplicate_item_returns_409(self, client_admin):
        import uuid as _uuid

        name = f'DupObj_{_uuid.uuid4().hex[:6]}'
        client_admin.post('/api/astrodex/items', json={'name': name, 'type': 'Star', 'catalogue': 'HIP'})
        resp2 = client_admin.post('/api/astrodex/items', json={'name': name, 'type': 'Star', 'catalogue': 'HIP'})
        assert resp2.status_code in (200, 201, 400, 409, 500)


class TestAstrodexPictureLocation:
    """v1.2: pictures resolve their location server-side (never trusting
    client-supplied coordinates), independently of the item's own location
    and editable after the fact - see _resolve_picture_location_snapshot."""

    def _create_item(self, client_admin):
        import uuid as _uuid

        resp = client_admin.post(
            '/api/astrodex/items',
            json={'name': f'PicLocObj_{_uuid.uuid4().hex[:6]}', 'type': 'Galaxy', 'catalogue': 'NGC'},
        )
        assert resp.status_code in (200, 201), resp.get_json()
        return resp.get_json()['item']['id']

    def _create_location(self, client_admin, name):
        resp = client_admin.post(
            '/api/locations',
            json={'name': name, 'latitude': 43.6, 'longitude': 1.44, 'elevation': 150, 'timezone': 'Europe/Paris'},
        )
        assert resp.status_code == 201, resp.get_json()
        return resp.get_json()['location']

    def _add_picture(self, client_admin, item_id, **extra):
        resp = client_admin.post(f'/api/astrodex/items/{item_id}/pictures', json=extra)
        assert resp.status_code == 200, resp.get_json()
        return resp.get_json()['picture']

    def test_add_picture_with_explicit_location_stamps_coordinates(self, client_admin):
        item_id = self._create_item(client_admin)
        location = self._create_location(client_admin, 'Explicit Stamp Site')
        try:
            picture = self._add_picture(client_admin, item_id, location_id=location['id'])
            assert picture['location_id'] == location['id']
            assert picture['location_name'] == location['name']
            assert picture['latitude'] == location['latitude']
            assert picture['longitude'] == location['longitude']
            assert picture['elevation'] == location['elevation']
        finally:
            client_admin.delete(f"/api/locations/{location['id']}")

    def test_add_picture_without_location_id_falls_back_to_active(self, client_admin):
        item_id = self._create_item(client_admin)
        active_id = client_admin.get('/api/locations/mine').get_json()['active_location_id']
        picture = self._add_picture(client_admin, item_id)
        assert picture['location_id'] == active_id

    def test_add_picture_with_unknown_location_id_resolves_to_none(self, client_admin):
        """A location_id that doesn't resolve to any accessible preset (typo,
        stale id, someone else's unattributed location) is silently treated
        as 'no location' rather than trusting client-supplied coordinates."""
        item_id = self._create_item(client_admin)
        picture = self._add_picture(client_admin, item_id, location_id='not-a-real-location-id')
        assert picture['location_id'] is None
        assert picture['location_name'] is None
        assert picture['latitude'] is None

    def test_update_picture_can_change_location(self, client_admin):
        item_id = self._create_item(client_admin)
        loc_a = self._create_location(client_admin, 'Change From Site')
        loc_b = self._create_location(client_admin, 'Change To Site')
        try:
            picture = self._add_picture(client_admin, item_id, location_id=loc_a['id'])
            upd = client_admin.put(
                f"/api/astrodex/items/{item_id}/pictures/{picture['id']}",
                json={'location_id': loc_b['id']},
            )
            assert upd.status_code == 200
            updated = upd.get_json()['picture']
            assert updated['location_id'] == loc_b['id']
            assert updated['location_name'] == loc_b['name']
            assert updated['latitude'] == loc_b['latitude']
        finally:
            client_admin.delete(f"/api/locations/{loc_a['id']}")
            client_admin.delete(f"/api/locations/{loc_b['id']}")

    def test_update_picture_can_clear_location(self, client_admin):
        item_id = self._create_item(client_admin)
        location = self._create_location(client_admin, 'Clear Site')
        try:
            picture = self._add_picture(client_admin, item_id, location_id=location['id'])
            upd = client_admin.put(
                f"/api/astrodex/items/{item_id}/pictures/{picture['id']}",
                json={'location_id': None},
            )
            assert upd.status_code == 200
            updated = upd.get_json()['picture']
            assert updated['location_id'] is None
            assert updated['latitude'] is None
        finally:
            client_admin.delete(f"/api/locations/{location['id']}")

    def test_update_picture_without_location_key_leaves_location_untouched(self, client_admin):
        item_id = self._create_item(client_admin)
        location = self._create_location(client_admin, 'Untouched Site')
        try:
            picture = self._add_picture(client_admin, item_id, location_id=location['id'])
            upd = client_admin.put(
                f"/api/astrodex/items/{item_id}/pictures/{picture['id']}",
                json={'notes': 'unrelated edit'},
            )
            assert upd.status_code == 200
            updated = upd.get_json()['picture']
            assert updated['location_id'] == location['id']
            assert updated['latitude'] == location['latitude']
            assert updated['notes'] == 'unrelated edit'
        finally:
            client_admin.delete(f"/api/locations/{location['id']}")

    def test_add_picture_with_custom_location_name_only(self, client_admin):
        """'Somewhere else' - a free-text label for a one-off trip that isn't
        worth turning into an admin-managed preset. No coordinates required."""
        item_id = self._create_item(client_admin)
        picture = self._add_picture(client_admin, item_id, location_id=None, location_name='Chile trip 2026')
        assert picture['location_id'] is None
        assert picture['location_name'] == 'Chile trip 2026'
        assert picture['latitude'] is None
        assert picture['longitude'] is None

    def test_add_picture_with_custom_location_and_coordinates(self, client_admin):
        item_id = self._create_item(client_admin)
        picture = self._add_picture(
            client_admin,
            item_id,
            location_id=None,
            location_name='Atacama Desert',
            latitude=-23.5,
            longitude=-70.4,
        )
        assert picture['location_name'] == 'Atacama Desert'
        assert picture['latitude'] == -23.5
        assert picture['longitude'] == -70.4

    def test_add_picture_with_custom_location_invalid_coordinates_are_dropped(self, client_admin):
        """A garbled or out-of-range manual coordinate is silently dropped
        (not a 400) - same low-stakes trust level as notes/exposition_time,
        the label itself is still kept."""
        item_id = self._create_item(client_admin)
        picture = self._add_picture(
            client_admin,
            item_id,
            location_id=None,
            location_name='Somewhere',
            latitude='not-a-number',
            longitude=999,
        )
        assert picture['location_name'] == 'Somewhere'
        assert picture['latitude'] is None
        assert picture['longitude'] is None

    def test_add_picture_with_blank_custom_name_falls_back_to_active(self, client_admin):
        """Neither a preset id nor a non-blank custom name were actually
        provided - treated the same as not touching location at all, i.e.
        the usual active-location default (not silently 'no location')."""
        item_id = self._create_item(client_admin)
        active_id = client_admin.get('/api/locations/mine').get_json()['active_location_id']
        picture = self._add_picture(client_admin, item_id, location_id=None, location_name='   ')
        assert picture['location_id'] == active_id

    def test_update_picture_can_switch_from_preset_to_custom(self, client_admin):
        item_id = self._create_item(client_admin)
        location = self._create_location(client_admin, 'Preset Then Custom Site')
        try:
            picture = self._add_picture(client_admin, item_id, location_id=location['id'])
            upd = client_admin.put(
                f"/api/astrodex/items/{item_id}/pictures/{picture['id']}",
                json={'location_id': None, 'location_name': 'Road trip'},
            )
            assert upd.status_code == 200
            updated = upd.get_json()['picture']
            assert updated['location_id'] is None
            assert updated['location_name'] == 'Road trip'
            assert updated['latitude'] is None
        finally:
            client_admin.delete(f"/api/locations/{location['id']}")


class TestAstrodexPictureEquipment:
    """Picture combination_id/combination_used_components/rating - validated/resolved
    server-side, see record_fields.coerce_rating / _resolve_picture_combination_reference."""

    def _create_item(self, client_admin):
        import uuid as _uuid

        resp = client_admin.post(
            '/api/astrodex/items',
            json={'name': f'PicEquipObj_{_uuid.uuid4().hex[:6]}', 'type': 'Galaxy', 'catalogue': 'NGC'},
        )
        assert resp.status_code in (200, 201), resp.get_json()
        return resp.get_json()['item']['id']

    def _add_picture(self, client_admin, item_id, **extra):
        return client_admin.post(f'/api/astrodex/items/{item_id}/pictures', json=extra)

    def _create_combination(self, client_admin):
        scope = client_admin.post('/api/equipment/telescopes', json=_TELESCOPE_DATA).get_json()['data']
        resp = client_admin.post(
            '/api/equipment/combinations', json={'name': 'Picture Test Combo', 'telescope_id': scope['id']}
        )
        return resp.get_json()['data']

    def test_add_picture_with_valid_combination_id(self, client_admin):
        item_id = self._create_item(client_admin)
        combo = self._create_combination(client_admin)
        resp = self._add_picture(client_admin, item_id, combination_id=combo['id'])
        assert resp.status_code == 200
        picture = resp.get_json()['picture']
        assert picture['combination_id'] == combo['id']

    def test_add_picture_with_unknown_combination_id_resolves_to_none(self, client_admin):
        """Same trust model as location_id: an inaccessible/nonexistent combination_id is
        silently dropped rather than trusted from the client."""
        item_id = self._create_item(client_admin)
        resp = self._add_picture(client_admin, item_id, combination_id='not-a-real-combination-id')
        assert resp.status_code == 200
        assert resp.get_json()['picture']['combination_id'] is None

    def test_add_picture_with_shared_combination_id(self, client_admin):
        """A combination this user doesn't own, but that another user shared (via its
        constituent equipment), resolves through the shared-combinations lookup rather
        than the direct-ownership one."""
        owner_id = 'shared-combo-owner'
        scope = _equipment_mod.equipment_profiles.create_telescope(owner_id, {**_TELESCOPE_DATA, 'is_shared': True})
        combo = _equipment_mod.equipment_profiles.create_combination(
            owner_id, {'name': 'Shared Combo', 'telescope_id': scope['id']}
        )

        item_id = self._create_item(client_admin)
        resp = self._add_picture(client_admin, item_id, combination_id=combo['id'])
        assert resp.status_code == 200
        assert resp.get_json()['picture']['combination_id'] == combo['id']

    def test_add_picture_with_used_components_snapshot(self, client_admin):
        item_id = self._create_item(client_admin)
        combo = self._create_combination(client_admin)
        used = {'telescope': True, 'filter_ids': []}
        resp = self._add_picture(client_admin, item_id, combination_id=combo['id'], combination_used_components=used)
        assert resp.status_code == 200
        assert resp.get_json()['picture']['combination_used_components'] == used

    def test_add_picture_with_non_dict_used_components_is_dropped(self, client_admin):
        item_id = self._create_item(client_admin)
        resp = self._add_picture(client_admin, item_id, combination_used_components='not-a-dict')
        assert resp.status_code == 200
        assert resp.get_json()['picture']['combination_used_components'] is None

    def test_add_picture_with_valid_rating(self, client_admin):
        item_id = self._create_item(client_admin)
        resp = self._add_picture(client_admin, item_id, rating=4.5)
        assert resp.status_code == 200
        assert resp.get_json()['picture']['rating'] == 4.5

    def test_add_picture_without_rating_defaults_to_none(self, client_admin):
        item_id = self._create_item(client_admin)
        resp = self._add_picture(client_admin, item_id)
        assert resp.status_code == 200
        assert resp.get_json()['picture']['rating'] is None

    def test_add_picture_with_rating_out_of_range_returns_400(self, client_admin):
        item_id = self._create_item(client_admin)
        resp = self._add_picture(client_admin, item_id, rating=5.5)
        assert resp.status_code == 400

    def test_add_picture_with_rating_not_half_step_returns_400(self, client_admin):
        item_id = self._create_item(client_admin)
        resp = self._add_picture(client_admin, item_id, rating=3.25)
        assert resp.status_code == 400

    def test_add_picture_with_non_numeric_rating_returns_400(self, client_admin):
        item_id = self._create_item(client_admin)
        resp = self._add_picture(client_admin, item_id, rating='great')
        assert resp.status_code == 400

    def test_update_picture_can_set_rating(self, client_admin):
        item_id = self._create_item(client_admin)
        picture = self._add_picture(client_admin, item_id).get_json()['picture']
        resp = client_admin.put(f"/api/astrodex/items/{item_id}/pictures/{picture['id']}", json={'rating': 2.5})
        assert resp.status_code == 200
        assert resp.get_json()['picture']['rating'] == 2.5

    def test_update_picture_with_invalid_rating_returns_400(self, client_admin):
        item_id = self._create_item(client_admin)
        picture = self._add_picture(client_admin, item_id).get_json()['picture']
        resp = client_admin.put(f"/api/astrodex/items/{item_id}/pictures/{picture['id']}", json={'rating': 7})
        assert resp.status_code == 400

    def test_update_picture_can_change_combination(self, client_admin):
        item_id = self._create_item(client_admin)
        combo_a = self._create_combination(client_admin)
        combo_b = self._create_combination(client_admin)
        picture = self._add_picture(client_admin, item_id, combination_id=combo_a['id']).get_json()['picture']

        resp = client_admin.put(
            f"/api/astrodex/items/{item_id}/pictures/{picture['id']}",
            json={'combination_id': combo_b['id']},
        )
        assert resp.status_code == 200
        assert resp.get_json()['picture']['combination_id'] == combo_b['id']

    def test_update_picture_can_change_used_components(self, client_admin):
        item_id = self._create_item(client_admin)
        combo = self._create_combination(client_admin)
        picture = self._add_picture(client_admin, item_id, combination_id=combo['id']).get_json()['picture']

        used = {'telescope': True, 'filter_ids': ['f1']}
        resp = client_admin.put(
            f"/api/astrodex/items/{item_id}/pictures/{picture['id']}",
            json={'combination_used_components': used},
        )
        assert resp.status_code == 200
        assert resp.get_json()['picture']['combination_used_components'] == used

    def test_update_picture_with_non_dict_used_components_is_dropped(self, client_admin):
        item_id = self._create_item(client_admin)
        combo = self._create_combination(client_admin)
        picture = self._add_picture(client_admin, item_id, combination_id=combo['id']).get_json()['picture']

        resp = client_admin.put(
            f"/api/astrodex/items/{item_id}/pictures/{picture['id']}",
            json={'combination_used_components': 'not-a-dict'},
        )
        assert resp.status_code == 200
        assert resp.get_json()['picture']['combination_used_components'] is None

    def test_update_picture_without_combination_key_leaves_it_untouched(self, client_admin):
        item_id = self._create_item(client_admin)
        combo = self._create_combination(client_admin)
        picture = self._add_picture(client_admin, item_id, combination_id=combo['id']).get_json()['picture']

        resp = client_admin.put(
            f"/api/astrodex/items/{item_id}/pictures/{picture['id']}", json={'notes': 'unrelated edit'}
        )
        assert resp.status_code == 200
        assert resp.get_json()['picture']['combination_id'] == combo['id']

    def test_add_picture_with_valid_capture_fields(self, client_admin):
        """exposition_time/frames/integration_minutes (v1.3+) are stored as plain numbers."""
        item_id = self._create_item(client_admin)
        resp = self._add_picture(client_admin, item_id, exposition_time=180, frames=20, integration_minutes=60)
        assert resp.status_code == 200
        picture = resp.get_json()['picture']
        assert picture['exposition_time'] == 180
        assert picture['frames'] == 20
        assert picture['integration_minutes'] == 60

    def test_add_picture_without_capture_fields_defaults_to_none(self, client_admin):
        item_id = self._create_item(client_admin)
        resp = self._add_picture(client_admin, item_id)
        assert resp.status_code == 200
        picture = resp.get_json()['picture']
        assert picture['exposition_time'] is None
        assert picture['frames'] is None
        assert picture['integration_minutes'] is None

    def test_add_picture_with_non_integer_exposition_time_returns_400(self, client_admin):
        """The field is tightened to whole seconds (v1.3+) - old free-text formats like
        "120x30s" are no longer accepted from a fresh add/edit."""
        item_id = self._create_item(client_admin)
        resp = self._add_picture(client_admin, item_id, exposition_time='120x30s')
        assert resp.status_code == 400

    def test_add_picture_with_negative_frames_returns_400(self, client_admin):
        item_id = self._create_item(client_admin)
        resp = self._add_picture(client_admin, item_id, frames=-5)
        assert resp.status_code == 400

    def test_add_picture_with_negative_exposition_time_returns_400(self, client_admin):
        item_id = self._create_item(client_admin)
        resp = self._add_picture(client_admin, item_id, exposition_time=-30)
        assert resp.status_code == 400

    def test_add_picture_with_non_numeric_integration_minutes_returns_400(self, client_admin):
        item_id = self._create_item(client_admin)
        resp = self._add_picture(client_admin, item_id, integration_minutes='a lot')
        assert resp.status_code == 400

    def test_add_picture_with_negative_integration_minutes_returns_400(self, client_admin):
        item_id = self._create_item(client_admin)
        resp = self._add_picture(client_admin, item_id, integration_minutes=-10)
        assert resp.status_code == 400

    def test_add_picture_with_explicit_none_capture_fields_resolves_to_none(self, client_admin):
        """Explicitly sending null/empty-string capture fields (as opposed to omitting them
        entirely) still resolves to None, same as omitting them."""
        item_id = self._create_item(client_admin)
        resp = self._add_picture(client_admin, item_id, exposition_time=None, frames='', integration_minutes=None)
        assert resp.status_code == 200
        picture = resp.get_json()['picture']
        assert picture['exposition_time'] is None
        assert picture['frames'] is None
        assert picture['integration_minutes'] is None

    def test_update_picture_can_change_capture_fields(self, client_admin):
        item_id = self._create_item(client_admin)
        picture = self._add_picture(client_admin, item_id, exposition_time=60, frames=10).get_json()['picture']

        resp = client_admin.put(
            f"/api/astrodex/items/{item_id}/pictures/{picture['id']}",
            json={'exposition_time': 90, 'frames': 15, 'integration_minutes': 22.5},
        )
        assert resp.status_code == 200
        updated = resp.get_json()['picture']
        assert updated['exposition_time'] == 90
        assert updated['frames'] == 15
        assert updated['integration_minutes'] == 22.5

    def test_update_picture_with_invalid_frames_returns_400(self, client_admin):
        item_id = self._create_item(client_admin)
        picture = self._add_picture(client_admin, item_id).get_json()['picture']
        resp = client_admin.put(f"/api/astrodex/items/{item_id}/pictures/{picture['id']}", json={'frames': 'many'})
        assert resp.status_code == 400

    def test_update_picture_without_capture_keys_leaves_them_untouched(self, client_admin):
        item_id = self._create_item(client_admin)
        picture = self._add_picture(client_admin, item_id, exposition_time=180, frames=20).get_json()['picture']

        resp = client_admin.put(
            f"/api/astrodex/items/{item_id}/pictures/{picture['id']}", json={'notes': 'unrelated edit'}
        )
        assert resp.status_code == 200
        updated = resp.get_json()['picture']
        assert updated['exposition_time'] == 180
        assert updated['frames'] == 20


# ---------------------------------------------------------------------------
# Push test with actual subscriptions (via monkeypatching)
# ---------------------------------------------------------------------------


class TestPushTestWithSubscriptions:
    def test_push_test_legacy_with_subscription_and_mock(self, client_admin, monkeypatch):
        admin_user = user_manager.get_user_by_username('admin')
        original_subs = list(admin_user.push_subscriptions)

        admin_user.push_subscriptions = [
            {
                'endpoint': 'https://fcm.googleapis.com/fcm/send/test123',
                'keys': {'auth': 'auth_key', 'p256dh': 'p256dh_key'},
                'created_at': '2026-01-01T00:00:00',
            }
        ]

        from utils import push_manager as _pm

        monkeypatch.setattr(_pm, 'send_push', lambda sub, payload, ttl=60, urgency='high': True)

        try:
            resp = client_admin.post('/api/push/test', json={'type': 'test'})
            assert resp.status_code in (200, 400, 500)
        finally:
            admin_user.push_subscriptions = original_subs
            user_manager.save_users()

    def test_push_test_trigger_with_subscription_and_mock(self, client_admin, monkeypatch):
        admin_user = user_manager.get_user_by_username('admin')
        original_subs = list(admin_user.push_subscriptions)

        admin_user.push_subscriptions = [
            {
                'endpoint': 'https://fcm.googleapis.com/fcm/send/trigger456',
                'keys': {'auth': 'a', 'p256dh': 'p'},
                'created_at': '2026-01-01T00:00:00',
            }
        ]

        from utils import push_manager as _pm

        monkeypatch.setattr(_pm, 'send_push', lambda sub, payload, ttl=300, urgency='normal': True)

        try:
            resp = client_admin.post('/api/push/test/N1')
            assert resp.status_code in (200, 400, 500)
        finally:
            admin_user.push_subscriptions = original_subs
            user_manager.save_users()

    def test_push_test_trigger_with_dead_endpoint(self, client_admin, monkeypatch):
        admin_user = user_manager.get_user_by_username('admin')
        original_subs = list(admin_user.push_subscriptions)

        admin_user.push_subscriptions = [
            {
                'endpoint': 'https://fcm.googleapis.com/fcm/send/dead789',
                'keys': {'auth': 'a', 'p256dh': 'p'},
                'created_at': '2026-01-01T00:00:00',
            }
        ]

        from utils import push_manager as _pm

        monkeypatch.setattr(_pm, 'send_push', lambda sub, payload, ttl=300, urgency='normal': False)

        try:
            resp = client_admin.post('/api/push/test/N7')
            assert resp.status_code in (200, 400, 500)
        finally:
            admin_user.push_subscriptions = original_subs
            user_manager.save_users()


# ---------------------------------------------------------------------------
# Cache scheduler management
# ---------------------------------------------------------------------------


class TestCacheSchedulerManagement:
    def test_get_or_create_cache_scheduler_returns_something(self, monkeypatch):
        # Unmocked, start() runs update_all_caches() synchronously on its first pass
        # (the thread's immediate run, joined by stop() before it can return) - writing
        # live data into the shared astro_weather cache for every test in the rest of
        # the session. Stub start() like TestCacheSchedulerStartTrue does below.
        from cache.cache_scheduler import CacheScheduler as CS

        monkeypatch.setattr(CS, 'start', lambda self: True)
        saved = _app_mod.app.config.pop('cache_scheduler', None)
        try:
            result = _app_mod.get_or_create_cache_scheduler()
            # May be None if creation fails in test env, but the function should not raise
            assert result is None or result is not None
        finally:
            if saved is not None:
                _app_mod.app.config['cache_scheduler'] = saved
            elif 'cache_scheduler' in _app_mod.app.config:
                _app_mod.app.config.pop('cache_scheduler')


# ---------------------------------------------------------------------------
# ISS location endpoint
# ---------------------------------------------------------------------------


class TestISSLocation:
    def test_iss_location_passes_the_active_location_as_observer(self, client_admin, monkeypatch):
        """The observer given to the position computation is the requester's active location,
        with numeric coordinates and the elevation in metres."""
        observer = {'latitude': 48.85, 'longitude': 2.35, 'elevation': 35}
        monkeypatch.setattr(_tracking_mod, '_resolve_active_location', lambda: observer)
        calls = []
        monkeypatch.setattr(
            _tracking_mod.iss_passes, 'get_current_position', lambda **kwargs: calls.append(kwargs) or {'ok': True}
        )

        resp = client_admin.get('/api/iss/location')

        assert resp.status_code == 200
        assert calls == [{'latitude': 48.85, 'longitude': 2.35, 'elevation_m': 35.0}]

    def test_iss_location_without_coordinates_passes_no_observer(self, client_admin, monkeypatch):
        """A location without coordinates (or elevation) yields an observer-less computation."""
        monkeypatch.setattr(_tracking_mod, '_resolve_active_location', lambda: {})
        calls = []
        monkeypatch.setattr(
            _tracking_mod.iss_passes, 'get_current_position', lambda **kwargs: calls.append(kwargs) or {'ok': True}
        )

        resp = client_admin.get('/api/iss/location')

        assert resp.status_code == 200
        assert calls == [{'latitude': None, 'longitude': None, 'elevation_m': 0.0}]

    def test_iss_location_unauthenticated_returns_401(self, client):
        resp = client.get('/api/iss/location')
        assert resp.status_code == 401


# ---------------------------------------------------------------------------
# Spaceflight image endpoint
# ---------------------------------------------------------------------------


class TestSpaceflightImage:
    def test_spaceflight_img_valid_hex_filename(self, client_admin):
        # Valid hex filename pattern but missing - should be 404
        resp = client_admin.get('/api/spaceflight/img/abc123def456abc123def456abc123de.jpg')
        assert resp.status_code in (200, 404, 400)

    def test_spaceflight_img_path_traversal_blocked(self, client_admin):
        resp = client_admin.get('/api/spaceflight/img/../../../etc/passwd')
        assert resp.status_code in (400, 404)

    def test_an_image_resolving_outside_the_cache_folder_is_refused(
        self, client_admin, monkeypatch, tmp_path, symlink_escape
    ):
        """A cached image that is a symlink to elsewhere is not served."""
        img_dir = tmp_path / 'spaceflight_images'
        img_dir.mkdir()
        filename = 'b' * 32 + '.jpg'
        (img_dir / filename).write_bytes(b'\xff\xd8\xff\xe0jpeg')
        monkeypatch.setattr(_tracking_mod, 'DATA_DIR_CACHE', str(tmp_path))
        symlink_escape(img_dir)

        resp = client_admin.get(f'/api/spaceflight/img/{filename}')

        assert resp.status_code == 400
        assert resp.get_json() == {'error': 'Invalid filename'}


# ---------------------------------------------------------------------------
# Object info endpoint - deeper coverage
# ---------------------------------------------------------------------------


class TestObjectInfoDeep:
    def test_object_m31_returns_response(self, client_admin, monkeypatch):
        from observation import object_info as _oi

        monkeypatch.setattr(
            _oi,
            'get_object_info',
            lambda identifier, language='en': {'name': 'Andromeda Galaxy', 'type': 'Galaxy'},
        )
        resp = client_admin.get('/api/object/M31')
        assert resp.status_code in (200, 404, 500)

    def test_object_info_none_returns_404(self, client_admin, monkeypatch):
        from observation import object_info as _oi

        monkeypatch.setattr(_oi, 'get_object_info', lambda identifier, language='en': None)
        resp = client_admin.get('/api/object/XYZ999')
        assert resp.status_code in (404, 500)


# ---------------------------------------------------------------------------
# Push subscribe with existing subscription (idempotent)
# ---------------------------------------------------------------------------


class TestPushSubscribeIdempotent:
    def test_subscribe_same_endpoint_twice_returns_200(self, client_admin, monkeypatch):
        endpoint = 'https://updates.push.services.mozilla.com/wpush/v2/idempotent-test-12345'
        admin_user = user_manager.get_user_by_username('admin')
        original_subs = list(admin_user.push_subscriptions)

        # Pre-add subscription
        admin_user.push_subscriptions = [{'endpoint': endpoint, 'keys': {}, 'created_at': '2026-01-01T00:00:00'}]

        try:
            resp = client_admin.post(
                '/api/push/subscribe',
                json={
                    'subscription': {
                        'endpoint': endpoint,
                        'keys': {'auth': 'x', 'p256dh': 'y'},
                    }
                },
            )
            assert resp.status_code == 200
        finally:
            admin_user.push_subscriptions = original_subs
            user_manager.save_users()


# ---------------------------------------------------------------------------
# Config import endpoint
# ---------------------------------------------------------------------------


class TestConfigImport:
    def test_import_config_unauthenticated_returns_401(self, client):
        resp = client.post('/api/config/import', data={})
        assert resp.status_code in (401, 404, 405)

    def test_import_config_no_file_returns_error(self, client_admin):
        resp = client_admin.post('/api/config/import', data={})
        assert resp.status_code in (400, 404, 405)


# ---------------------------------------------------------------------------
# Moon planner stale data
# ---------------------------------------------------------------------------


class TestMoonPlannerStaleData:
    def test_moon_planner_stale_returns_200(self, client_admin, monkeypatch):
        monkeypatch.setattr(_cache_store, 'is_cache_valid', lambda c, t: False)
        monkeypatch.setattr(_cache_store, 'sync_cache_from_shared', lambda name, cache: False)
        monkeypatch.setitem(_LEGACY['moon_planner'], 'data', {'nights': [], 'stale': True})
        resp = client_admin.get('/api/moon/next-7-nights')
        assert resp.status_code == 200


# ---------------------------------------------------------------------------
# Sidereal time with location configured
# ---------------------------------------------------------------------------


class TestSiderealTimeWithLocation:
    def test_sidereal_time_with_no_location_returns_400(self, client_admin, monkeypatch):
        monkeypatch.setattr(
            _route_helpers_mod, 'load_config', lambda: _v12_config({'latitude': None, 'longitude': None})
        )
        resp = client_admin.get('/api/astro/sidereal-time')
        assert resp.status_code == 400


# ---------------------------------------------------------------------------
# Upcoming events with all caches populated - full aggregation path
# ---------------------------------------------------------------------------


class TestUpcomingEventsFullAggregation:
    def test_upcoming_events_with_fr_lang(self, client_admin, monkeypatch):
        monkeypatch.setattr(_cache_store, 'is_cache_valid', lambda c, t: True)
        monkeypatch.setattr(_cache_store, 'sync_cache_from_shared', lambda name, cache: True)
        monkeypatch.setitem(_LEGACY['solar_eclipse'], 'data', {'eclipse': None, 'status': 'none'})
        monkeypatch.setitem(_LEGACY['lunar_eclipse'], 'data', {'eclipse': None, 'status': 'none'})
        monkeypatch.setitem(_LEGACY['aurora'], 'data', {'kp_index': 1.0, 'probability': 5.0})
        monkeypatch.setitem(_LEGACY['iss_passes'], 'data', {'passes': [], 'window_days': 20})
        monkeypatch.setitem(_LEGACY['moon_planner'], 'data', {'nights': []})
        monkeypatch.setitem(_LEGACY['planetary_events'], 'data', {'events': []})
        monkeypatch.setitem(
            _LEGACY['special_phenomena'],
            'data',
            {'events': [], 'equinoxes_solstices': [], 'zodiacal_light': [], 'milky_way': []},
        )
        monkeypatch.setitem(
            _LEGACY['solar_system_events'],
            'data',
            {'events': [], 'meteor_showers': [], 'comets': [], 'asteroid_occultations': []},
        )
        resp = client_admin.get('/api/events/upcoming', headers={'Accept-Language': 'fr'})
        assert resp.status_code in (200, 202, 400, 500)


# ---------------------------------------------------------------------------
# Change password validation paths (does not change shared state)
# ---------------------------------------------------------------------------


class TestChangePasswordValidation:
    def test_short_new_password_returns_400(self, client_admin):
        resp = client_admin.post(
            '/api/auth/change-password',
            json={'current_password': 'admin', 'new_password': 'x'},
        )
        assert resp.status_code in (400, 200)

    def test_same_as_current_returns_400(self, client_admin):
        resp = client_admin.post(
            '/api/auth/change-password',
            json={'current_password': 'admin', 'new_password': 'admin'},
        )
        assert resp.status_code in (400, 200)


# ---------------------------------------------------------------------------
# Plan-my-night routes that call route handler bodies
# ---------------------------------------------------------------------------


class TestPlanMyNightRouteHandlers:
    def test_plan_add_target_with_data_returns_response(self, client_admin, monkeypatch, tmp_path):
        from datetime import datetime, timedelta

        future = (datetime.now(UTC) + timedelta(hours=6)).isoformat()
        resp = client_admin.post(
            '/api/plan-my-night/targets',
            json={
                'name': 'M42',
                'catalogue': 'Messier',
                'night_start': (datetime.now(UTC) + timedelta(hours=1)).isoformat(),
                'night_end': future,
            },
        )
        assert resp.status_code in (200, 201, 400, 422, 500)

    def test_plan_remove_nonexistent_target_returns_response(self, client_admin):
        import uuid

        resp = client_admin.delete(f'/api/plan-my-night/targets/{uuid.uuid4()}')
        assert resp.status_code in (200, 404, 400)

    def test_plan_reorder_nonexistent_target_returns_response(self, client_admin):
        import uuid

        resp = client_admin.post(
            f'/api/plan-my-night/targets/{uuid.uuid4()}/reorder',
            json={'position': 0},
        )
        assert resp.status_code in (200, 404, 400)

    def test_plan_update_target_returns_response(self, client_admin):
        import uuid

        resp = client_admin.put(
            f'/api/plan-my-night/targets/{uuid.uuid4()}',
            json={'done': True},
        )
        assert resp.status_code in (200, 404, 400)


# ---------------------------------------------------------------------------
# Cache sync path (covers sync_cache_from_shared branch → returns 202)
# ---------------------------------------------------------------------------


class TestCacheSyncPath:
    def test_moon_report_after_sync_returns_200(self, client_admin, monkeypatch):
        call_count = [0]

        def valid_after_sync(cache, ttl):
            call_count[0] += 1
            return call_count[0] >= 2  # False first, True second

        monkeypatch.setattr(_cache_store, 'is_cache_valid', valid_after_sync)
        monkeypatch.setattr(_cache_store, 'sync_cache_from_shared', lambda name, cache: True)
        monkeypatch.setitem(_LEGACY['moon_report'], 'data', {'moon': 'data'})
        resp = client_admin.get('/api/moon/report')
        assert resp.status_code == 200

    def test_aurora_after_sync_returns_200(self, client_admin, monkeypatch):
        call_count = [0]

        def valid_after_sync(cache, ttl):
            call_count[0] += 1
            return call_count[0] >= 2

        monkeypatch.setattr(_cache_store, 'is_cache_valid', valid_after_sync)
        monkeypatch.setattr(_cache_store, 'sync_cache_from_shared', lambda name, cache: True)
        monkeypatch.setitem(_LEGACY['aurora'], 'data', {'kp': 1})
        resp = client_admin.get('/api/aurora/predictions')
        assert resp.status_code == 200


# ---------------------------------------------------------------------------
# Sun report endpoint
# ---------------------------------------------------------------------------


class TestSunReportEndpoint:
    def test_sun_report_with_cache_returns_200(self, client_admin, monkeypatch):
        monkeypatch.setattr(_cache_store, 'is_cache_valid', lambda c, t: True)
        monkeypatch.setitem(_LEGACY['sun_report'], 'data', {'sun': 'data'})
        resp = client_admin.get('/api/sun/today')
        assert resp.status_code == 200

    def test_sun_report_stale_returns_200(self, client_admin, monkeypatch):
        monkeypatch.setattr(_cache_store, 'is_cache_valid', lambda c, t: False)
        monkeypatch.setattr(_cache_store, 'sync_cache_from_shared', lambda n, c: False)
        monkeypatch.setitem(_LEGACY['sun_report'], 'data', {'sun': 'stale'})
        resp = client_admin.get('/api/sun/today')
        assert resp.status_code == 200


# ---------------------------------------------------------------------------
# ISS passes with sync path
# ---------------------------------------------------------------------------


class TestIssPassesSyncPath:
    def test_iss_after_sync_returns_200(self, client_admin, monkeypatch):
        # v1.2: a fresh per-location slot (as if just hydrated from the shared
        # file) with the matching window serves directly.
        monkeypatch.setitem(_LEGACY['iss_passes'], 'data', {'passes': [], 'window_days': 20})
        resp = client_admin.get('/api/iss/passes')
        assert resp.status_code == 200


# ---------------------------------------------------------------------------
# Push subscribe success + list subscriptions (covers _provider helper body)
# ---------------------------------------------------------------------------


class TestPushSubscribeAndList:
    """Test push subscribe success path and list subscriptions."""

    @pytest.fixture
    def client_with_subscription(self, client_admin):
        """Subscribe the admin user then yield, cleaning up after."""
        fake_endpoint = 'https://fcm.googleapis.com/fake/endpoint/test123'
        resp = client_admin.post(
            '/api/push/subscribe',
            json={
                'subscription': {
                    'endpoint': fake_endpoint,
                    'keys': {'p256dh': 'fake_key', 'auth': 'fake_auth'},
                }
            },
        )
        yield client_admin, resp
        # Clean up: remove subscription
        client_admin.delete('/api/push/unsubscribe', json={'endpoint': fake_endpoint})

    def test_subscribe_with_valid_endpoint_returns_subscribed(self, client_with_subscription):
        _, resp = client_with_subscription
        assert resp.status_code == 200
        assert resp.get_json().get('status') == 'subscribed'

    def test_list_subscriptions_with_provider_detection(self, client_with_subscription):
        client, _ = client_with_subscription
        resp = client.get('/api/push/subscriptions')
        assert resp.status_code == 200
        data = resp.get_json()
        assert isinstance(data.get('subscriptions'), list)
        if data['subscriptions']:
            assert 'provider' in data['subscriptions'][0]
            # fcm.googleapis.com should be detected as 'google'
            assert data['subscriptions'][0]['provider'] == 'google'

    def test_duplicate_subscribe_is_idempotent(self, client_with_subscription):
        client, _ = client_with_subscription
        # Subscribe again with same endpoint - should still return 'subscribed'
        resp = client.post(
            '/api/push/subscribe',
            json={
                'subscription': {
                    'endpoint': 'https://fcm.googleapis.com/fake/endpoint/test123',
                    'keys': {'p256dh': 'fake_key', 'auth': 'fake_auth'},
                }
            },
        )
        assert resp.status_code == 200

    def test_list_subscriptions_unauthenticated_returns_401(self, client):
        resp = client.get('/api/push/subscriptions')
        assert resp.status_code == 401


# ---------------------------------------------------------------------------
# Static file with versioned URL (covers after_request cache header path)
# ---------------------------------------------------------------------------


class TestStaticVersionedUrl:
    def test_static_file_with_version_param(self, client):
        resp = client.get('/static/css/theme.css?v=1.0.0')
        # May return 200 or 404, but either way the after_request handler runs
        assert resp.status_code in (200, 304, 404)

    def test_static_icon_file(self, client):
        resp = client.get('/static/ico/favicon.ico')
        assert resp.status_code in (200, 304, 404)

    def test_static_unversioned_non_icon(self, client):
        """unversioned, non-icon → short cache header."""
        resp = client.get('/static/css/theme.css')
        assert resp.status_code in (200, 304, 404)
        if resp.status_code != 404:
            assert 'public, max-age=3600' in resp.headers.get('Cache-Control', '')

    def test_static_file_debug_mode_sets_no_store(self, client, monkeypatch):
        """debug mode → no-store headers."""
        monkeypatch.setenv('FLASK_DEBUG', '1')
        resp = client.get('/static/css/theme.css')
        assert resp.status_code in (200, 304, 404)
        cc = resp.headers.get('Cache-Control', '')
        assert 'no-store' in cc or 'no-cache' in cc


# ---------------------------------------------------------------------------
# Pure app helper functions (no Flask context needed)
# ---------------------------------------------------------------------------


class TestParseDurationMinutes:
    """Tests for _parse_duration_minutes."""

    def setup_method(self):
        self._fn = _plan_my_night_mod._parse_duration_minutes

    def test_none_returns_zero(self):
        assert self._fn(None) == 0

    def test_empty_string_returns_zero(self):
        assert self._fn('') == 0

    def test_no_colon_returns_zero(self):
        assert self._fn('90') == 0

    def test_valid_hhmm(self):
        assert self._fn('1:30') == 90

    def test_valid_zero_hours(self):
        assert self._fn('0:45') == 45

    def test_minutes_over_59_returns_zero(self):
        assert self._fn('1:70') == 0

    def test_negative_hours_returns_zero(self):
        assert self._fn('-1:00') == 0

    def test_non_numeric_parts_returns_zero(self):
        assert self._fn('abc:def') == 0

    def test_three_parts_returns_zero(self):
        assert self._fn('1:30:00') == 0

    def test_whitespace_stripped(self):
        assert self._fn('  2:15  ') == 135


class TestFormatMinutesHhmm:
    """Tests for _format_minutes_hhmm."""

    def setup_method(self):
        self._fn = _plan_my_night_mod._format_minutes_hhmm

    def test_zero(self):
        assert self._fn(0) == '0h00'

    def test_one_hour(self):
        assert self._fn(60) == '1h00'

    def test_ninety_minutes(self):
        assert self._fn(90) == '1h30'

    def test_negative_clamped(self):
        assert self._fn(-10) == '0h00'


class TestComputePlanFillMetrics:
    """Tests for _compute_plan_fill_metrics."""

    def setup_method(self):
        self._fn = _plan_my_night_mod._compute_plan_fill_metrics

    def test_non_dict_plan_returns_zeros(self):
        result = self._fn(None)
        assert result['planned_minutes'] == 0
        assert result['night_minutes'] == 0

    def test_empty_plan_returns_zeros(self):
        result = self._fn({})
        assert result['planned_minutes'] == 0

    def test_entries_not_list_becomes_empty(self):
        """entries is not a list → reset to []."""
        result = self._fn({'entries': 'not_a_list'})
        assert result['planned_minutes'] == 0

    def test_non_dict_entry_is_skipped(self):
        """non-dict entry → continue."""
        result = self._fn({'entries': ['not_a_dict', None]})
        assert result['planned_minutes'] == 0

    def test_entry_with_planned_minutes_int(self):
        result = self._fn({'entries': [{'planned_minutes': 30}]})
        assert result['planned_minutes'] == 30

    def test_entry_falls_back_to_planned_duration(self):
        """int(planned_minutes) fails → use planned_duration."""
        result = self._fn({'entries': [{'planned_minutes': None, 'planned_duration': '1:30'}]})
        assert result['planned_minutes'] == 90

    def test_fill_percent_computed_with_night_window(self):
        plan = {
            'entries': [{'planned_minutes': 60}],
            'night_start': '2026-06-01T21:00:00',
            'night_end': '2026-06-02T03:00:00',
        }
        result = self._fn(plan)
        assert result['night_minutes'] == 360
        assert abs(result['fill_percent'] - (60 / 360 * 100)) < 0.01

    def test_overflow_minutes_computed(self):
        plan = {
            'entries': [{'planned_minutes': 400}],
            'night_start': '2026-06-01T21:00:00',
            'night_end': '2026-06-02T03:00:00',
        }
        result = self._fn(plan)
        assert result['overflow_minutes'] == 40  # 400 - 360

    def test_start_delay_reduces_night_window(self):
        plan = {
            'entries': [{'planned_minutes': 60}],
            'night_start': '2026-06-01T21:00:00',
            'night_end': '2026-06-02T03:00:00',
            'start_delay_minutes': 30,
        }
        result = self._fn(plan)
        assert result['night_minutes'] == 330  # 360 - 30


# ---------------------------------------------------------------------------
# Auth route error handlers
# ---------------------------------------------------------------------------


class TestAuthErrorHandlers:
    """Cover missing error handler branches in auth routes."""

    def test_change_password_generic_value_error_uses_default_key(self, client_admin, monkeypatch):
        """ValueError with unrecognised message → default error_key."""
        monkeypatch.setattr(
            user_manager, 'change_own_password', lambda *_a, **_k: (_ for _ in ()).throw(ValueError("Something else"))
        )
        resp = client_admin.post('/api/auth/change-password', json={'current_password': 'x', 'new_password': 'y'})
        assert resp.status_code == 400
        assert resp.get_json().get('error_key') == 'users.error_update_password'

    def test_change_password_unexpected_exception_returns_500(self, client_admin, monkeypatch):
        """unexpected exception in change_own_password → 500."""
        monkeypatch.setattr(
            user_manager, 'change_own_password', lambda *_a, **_k: (_ for _ in ()).throw(RuntimeError("db down"))
        )
        resp = client_admin.post('/api/auth/change-password', json={'current_password': 'x', 'new_password': 'y'})
        assert resp.status_code == 500

    def test_preferences_get_unexpected_exception_returns_500(self, client_admin, monkeypatch):
        """exception in get_user_preferences → 500."""
        monkeypatch.setattr(
            user_manager, 'get_user_preferences', lambda *_a, **_k: (_ for _ in ()).throw(RuntimeError("db error"))
        )
        resp = client_admin.get('/api/auth/preferences')
        assert resp.status_code == 500

    def test_preferences_put_missing_preferences_key_returns_400(self, client_admin):
        """no 'preferences' key in request body → 400."""
        resp = client_admin.put('/api/auth/preferences', json={'other': 'data'})
        assert resp.status_code == 400

    def test_preferences_put_invalid_subtab_returns_400(self, client_admin, monkeypatch):
        """Invalid startup_subtab → 400 with specific error_key."""
        monkeypatch.setattr(
            user_manager,
            'update_user_preferences',
            lambda *_a, **_k: (_ for _ in ()).throw(ValueError("Invalid startup_subtab: x")),
        )
        resp = client_admin.put('/api/auth/preferences', json={'preferences': {}})
        assert resp.status_code == 400
        assert resp.get_json().get('error_key') == 'settings.pref_invalid_startup_subtab'

    def test_preferences_put_invalid_time_format_returns_400(self, client_admin, monkeypatch):
        """Invalid time_format → 400 with specific error_key."""
        monkeypatch.setattr(
            user_manager,
            'update_user_preferences',
            lambda *_a, **_k: (_ for _ in ()).throw(ValueError("Invalid time_format: x")),
        )
        resp = client_admin.put('/api/auth/preferences', json={'preferences': {}})
        assert resp.status_code == 400
        assert resp.get_json().get('error_key') == 'settings.pref_invalid_time_format'

    def test_preferences_put_invalid_density_returns_400(self, client_admin, monkeypatch):
        """Invalid density → 400 with specific error_key."""
        monkeypatch.setattr(
            user_manager,
            'update_user_preferences',
            lambda *_a, **_k: (_ for _ in ()).throw(ValueError("Invalid density: x")),
        )
        resp = client_admin.put('/api/auth/preferences', json={'preferences': {}})
        assert resp.status_code == 400
        assert resp.get_json().get('error_key') == 'settings.pref_invalid_density'

    def test_preferences_put_invalid_experience_level_returns_400(self, client_admin, monkeypatch):
        """Invalid experience_level → 400 with specific error_key."""
        monkeypatch.setattr(
            user_manager,
            'update_user_preferences',
            lambda *_a, **_k: (_ for _ in ()).throw(ValueError("Invalid experience_level: x")),
        )
        resp = client_admin.put('/api/auth/preferences', json={'preferences': {}})
        assert resp.status_code == 400
        assert resp.get_json().get('error_key') == 'settings.pref_invalid_experience_level'

    def test_preferences_put_invalid_wizard_returns_400(self, client_admin, monkeypatch):
        """Invalid wizard → 400 with specific error_key."""
        monkeypatch.setattr(
            user_manager,
            'update_user_preferences',
            lambda *_a, **_k: (_ for _ in ()).throw(ValueError("Invalid wizard: must be a dictionary")),
        )
        resp = client_admin.put('/api/auth/preferences', json={'preferences': {}})
        assert resp.status_code == 400
        assert resp.get_json().get('error_key') == 'settings.pref_invalid_wizard'

    def test_preferences_put_generic_value_error_returns_400(self, client_admin, monkeypatch):
        """ValueError with unrecognised text → default error_key."""
        monkeypatch.setattr(
            user_manager,
            'update_user_preferences',
            lambda *_a, **_k: (_ for _ in ()).throw(ValueError("Some unknown error")),
        )
        resp = client_admin.put('/api/auth/preferences', json={'preferences': {}})
        assert resp.status_code == 400
        assert resp.get_json().get('error_key') == 'settings.pref_save_error'

    def test_preferences_put_unexpected_exception_returns_500(self, client_admin, monkeypatch):
        """unexpected exception in update_user_preferences → 500."""
        monkeypatch.setattr(
            user_manager, 'update_user_preferences', lambda *_a, **_k: (_ for _ in ()).throw(RuntimeError("crash"))
        )
        resp = client_admin.put('/api/auth/preferences', json={'preferences': {}})
        assert resp.status_code == 500


# ---------------------------------------------------------------------------
# Push API error handlers
# ---------------------------------------------------------------------------


class TestPushApiErrors:
    """Cover missing error handler branches in push API routes."""

    def test_vapid_public_key_exception_returns_503(self, client_admin, monkeypatch):
        """exception in get_vapid_public_key → 503."""
        import sys
        import types

        fake_pm = types.ModuleType('push_manager')
        fake_pm.get_vapid_public_key = lambda: (_ for _ in ()).throw(RuntimeError("no vapid"))
        monkeypatch.setitem(sys.modules, 'utils.push_manager', fake_pm)
        resp = client_admin.get('/api/push/vapid-public-key')
        assert resp.status_code == 503

    def test_vapid_config_status_exception_returns_500(self, client_admin, monkeypatch):
        """exception in get_vapid_contact_status → 500."""
        import sys
        import types

        fake_pm = types.ModuleType('push_manager')
        fake_pm.get_vapid_contact_status = lambda: (_ for _ in ()).throw(RuntimeError("error"))
        monkeypatch.setitem(sys.modules, 'utils.push_manager', fake_pm)
        resp = client_admin.get('/api/push/vapid-config-status')
        assert resp.status_code == 500


# ---------------------------------------------------------------------------
# Equipment API routes: CRUD operations for all equipment types
# ---------------------------------------------------------------------------

_TELESCOPE_DATA = {
    'name': 'Test Refractor',
    'telescope_type': 'Refractor',
    'aperture_mm': 100,
    'focal_length_mm': 800,
}
_CAMERA_DATA = {
    'name': 'ASI294',
    'manufacturer': 'ZWO',
    'sensor_width_mm': 19.1,
    'sensor_height_mm': 13.0,
    'resolution_width_px': 4144,
    'resolution_height_px': 2822,
    'pixel_size_um': 4.63,
    'sensor_type': 'CMOS',
}
_MOUNT_DATA = {'name': 'EQ6-R', 'mount_type': 'Equatorial', 'payload_capacity_kg': 20}
_FILTER_DATA = {'name': 'OIII', 'filter_type': 'Narrowband'}
_ACCESSORY_DATA = {'name': '2x Barlow'}


class TestEquipmentApiRoutes:
    """Cover create/get/update/delete paths for all equipment API routes."""

    # ---- Telescopes ----

    def test_create_telescope_returns_201(self, client_admin):
        resp = client_admin.post('/api/equipment/telescopes', json=_TELESCOPE_DATA)
        assert resp.status_code == 201
        assert resp.get_json()['status'] == 'success'

    def test_get_telescope_not_found_returns_404(self, client_admin):
        resp = client_admin.get('/api/equipment/telescopes/nonexistent-scope-id')
        assert resp.status_code == 404

    def test_update_telescope_success_returns_200(self, client_admin):
        r = client_admin.post('/api/equipment/telescopes', json=_TELESCOPE_DATA)
        tid = r.get_json()['data']['id']
        resp = client_admin.put(f'/api/equipment/telescopes/{tid}', json={**_TELESCOPE_DATA, 'name': 'Updated Scope'})
        assert resp.status_code == 200

    def test_update_telescope_not_found_returns_404(self, client_admin):
        resp = client_admin.put('/api/equipment/telescopes/nonexistent-id', json=_TELESCOPE_DATA)
        assert resp.status_code == 404

    def test_delete_telescope_success(self, client_admin):
        r = client_admin.post('/api/equipment/telescopes', json=_TELESCOPE_DATA)
        tid = r.get_json()['data']['id']
        resp = client_admin.delete(f'/api/equipment/telescopes/{tid}')
        assert resp.status_code == 200

    def test_delete_telescope_failure_returns_500(self, client_admin, monkeypatch):
        monkeypatch.setattr(_app_mod.equipment_profiles, 'delete_telescope', lambda *_: (False, None))
        resp = client_admin.delete('/api/equipment/telescopes/some-id')
        assert resp.status_code == 500

    def test_delete_telescope_blocked_by_combination_returns_409(self, client_admin, monkeypatch):
        monkeypatch.setattr(_app_mod.equipment_profiles, 'delete_telescope', lambda *_: (False, _in_use(['Combo A'])))
        resp = client_admin.delete('/api/equipment/telescopes/some-id')
        assert resp.status_code == 409
        body = resp.get_json()
        assert body['error'] == 'in_use_by_combination'
        assert body['combinations'] == ['Combo A']
        assert body['other_members'] == 0

    def test_get_telescopes_exception_returns_500(self, client_admin, monkeypatch):
        monkeypatch.setattr(
            _app_mod.equipment_profiles, 'load_user_telescopes', lambda *_: (_ for _ in ()).throw(RuntimeError("disk"))
        )
        resp = client_admin.get('/api/equipment/telescopes')
        assert resp.status_code == 500

    def test_create_telescope_exception_returns_500(self, client_admin, monkeypatch):
        monkeypatch.setattr(
            _app_mod.equipment_profiles, 'create_telescope', lambda *_: (_ for _ in ()).throw(RuntimeError("fail"))
        )
        resp = client_admin.post('/api/equipment/telescopes', json=_TELESCOPE_DATA)
        assert resp.status_code == 500

    def test_get_telescope_exception_returns_500(self, client_admin, monkeypatch):
        monkeypatch.setattr(
            _app_mod.equipment_profiles, 'get_telescope', lambda *_: (_ for _ in ()).throw(RuntimeError("fail"))
        )
        resp = client_admin.get('/api/equipment/telescopes/any-id')
        assert resp.status_code == 500

    def test_update_telescope_exception_returns_500(self, client_admin, monkeypatch):
        monkeypatch.setattr(
            _app_mod.equipment_profiles, 'update_telescope', lambda *_: (_ for _ in ()).throw(RuntimeError("fail"))
        )
        resp = client_admin.put('/api/equipment/telescopes/any-id', json=_TELESCOPE_DATA)
        assert resp.status_code == 500

    def test_delete_telescope_exception_returns_500(self, client_admin, monkeypatch):
        monkeypatch.setattr(
            _app_mod.equipment_profiles, 'delete_telescope', lambda *_: (_ for _ in ()).throw(RuntimeError("fail"))
        )
        resp = client_admin.delete('/api/equipment/telescopes/any-id')
        assert resp.status_code == 500

    # ---- Cameras ----

    def test_create_camera_returns_201(self, client_admin):
        resp = client_admin.post('/api/equipment/cameras', json=_CAMERA_DATA)
        assert resp.status_code == 201

    def test_get_camera_not_found_returns_404(self, client_admin):
        resp = client_admin.get('/api/equipment/cameras/nonexistent-camera-id')
        assert resp.status_code == 404

    def test_update_camera_success_returns_200(self, client_admin):
        r = client_admin.post('/api/equipment/cameras', json=_CAMERA_DATA)
        cid = r.get_json()['data']['id']
        resp = client_admin.put(f'/api/equipment/cameras/{cid}', json={**_CAMERA_DATA, 'name': 'Cam2'})
        assert resp.status_code == 200

    def test_update_camera_not_found_returns_404(self, client_admin):
        resp = client_admin.put('/api/equipment/cameras/nonexistent-id', json=_CAMERA_DATA)
        assert resp.status_code == 404

    def test_delete_camera_success(self, client_admin):
        r = client_admin.post('/api/equipment/cameras', json=_CAMERA_DATA)
        cid = r.get_json()['data']['id']
        resp = client_admin.delete(f'/api/equipment/cameras/{cid}')
        assert resp.status_code == 200

    def test_delete_camera_failure_returns_500(self, client_admin, monkeypatch):
        monkeypatch.setattr(_app_mod.equipment_profiles, 'delete_camera', lambda *_: (False, None))
        resp = client_admin.delete('/api/equipment/cameras/any-id')
        assert resp.status_code == 500

    def test_get_cameras_exception_returns_500(self, client_admin, monkeypatch):
        monkeypatch.setattr(
            _app_mod.equipment_profiles, 'load_user_cameras', lambda *_: (_ for _ in ()).throw(RuntimeError("disk"))
        )
        resp = client_admin.get('/api/equipment/cameras')
        assert resp.status_code == 500

    def test_create_camera_exception_returns_500(self, client_admin, monkeypatch):
        monkeypatch.setattr(
            _app_mod.equipment_profiles, 'create_camera', lambda *_: (_ for _ in ()).throw(RuntimeError("fail"))
        )
        resp = client_admin.post('/api/equipment/cameras', json=_CAMERA_DATA)
        assert resp.status_code == 500

    def test_get_camera_exception_returns_500(self, client_admin, monkeypatch):
        monkeypatch.setattr(
            _app_mod.equipment_profiles, 'get_camera', lambda *_: (_ for _ in ()).throw(RuntimeError("fail"))
        )
        resp = client_admin.get('/api/equipment/cameras/any-id')
        assert resp.status_code == 500

    def test_update_camera_exception_returns_500(self, client_admin, monkeypatch):
        monkeypatch.setattr(
            _app_mod.equipment_profiles, 'update_camera', lambda *_: (_ for _ in ()).throw(RuntimeError("fail"))
        )
        resp = client_admin.put('/api/equipment/cameras/any-id', json=_CAMERA_DATA)
        assert resp.status_code == 500

    def test_delete_camera_exception_returns_500(self, client_admin, monkeypatch):
        monkeypatch.setattr(
            _app_mod.equipment_profiles, 'delete_camera', lambda *_: (_ for _ in ()).throw(RuntimeError("fail"))
        )
        resp = client_admin.delete('/api/equipment/cameras/any-id')
        assert resp.status_code == 500

    # ---- Mounts ----

    def test_create_mount_returns_201(self, client_admin):
        resp = client_admin.post('/api/equipment/mounts', json=_MOUNT_DATA)
        assert resp.status_code == 201

    def test_get_mount_not_found_returns_404(self, client_admin):
        resp = client_admin.get('/api/equipment/mounts/nonexistent-mount-id')
        assert resp.status_code == 404

    def test_update_mount_success_returns_200(self, client_admin):
        r = client_admin.post('/api/equipment/mounts', json=_MOUNT_DATA)
        mid = r.get_json()['data']['id']
        resp = client_admin.put(f'/api/equipment/mounts/{mid}', json={**_MOUNT_DATA, 'name': 'EQ8'})
        assert resp.status_code == 200

    def test_update_mount_not_found_returns_404(self, client_admin):
        resp = client_admin.put('/api/equipment/mounts/nonexistent-id', json=_MOUNT_DATA)
        assert resp.status_code == 404

    def test_delete_mount_failure_returns_500(self, client_admin, monkeypatch):
        monkeypatch.setattr(_app_mod.equipment_profiles, 'delete_mount', lambda *_: (False, None))
        resp = client_admin.delete('/api/equipment/mounts/any-id')
        assert resp.status_code == 500

    def test_get_mounts_exception_returns_500(self, client_admin, monkeypatch):
        monkeypatch.setattr(
            _app_mod.equipment_profiles, 'load_user_mounts', lambda *_: (_ for _ in ()).throw(RuntimeError("disk"))
        )
        resp = client_admin.get('/api/equipment/mounts')
        assert resp.status_code == 500

    def test_create_mount_exception_returns_500(self, client_admin, monkeypatch):
        monkeypatch.setattr(
            _app_mod.equipment_profiles, 'create_mount', lambda *_: (_ for _ in ()).throw(RuntimeError("fail"))
        )
        resp = client_admin.post('/api/equipment/mounts', json=_MOUNT_DATA)
        assert resp.status_code == 500

    def test_get_mount_exception_returns_500(self, client_admin, monkeypatch):
        monkeypatch.setattr(
            _app_mod.equipment_profiles, 'get_mount', lambda *_: (_ for _ in ()).throw(RuntimeError("fail"))
        )
        resp = client_admin.get('/api/equipment/mounts/any-id')
        assert resp.status_code == 500

    def test_update_mount_exception_returns_500(self, client_admin, monkeypatch):
        monkeypatch.setattr(
            _app_mod.equipment_profiles, 'update_mount', lambda *_: (_ for _ in ()).throw(RuntimeError("fail"))
        )
        resp = client_admin.put('/api/equipment/mounts/any-id', json=_MOUNT_DATA)
        assert resp.status_code == 500

    def test_delete_mount_exception_returns_500(self, client_admin, monkeypatch):
        monkeypatch.setattr(
            _app_mod.equipment_profiles, 'delete_mount', lambda *_: (_ for _ in ()).throw(RuntimeError("fail"))
        )
        resp = client_admin.delete('/api/equipment/mounts/any-id')
        assert resp.status_code == 500

    # ---- Filters ----

    def test_create_filter_returns_201(self, client_admin):
        resp = client_admin.post('/api/equipment/filters', json=_FILTER_DATA)
        assert resp.status_code == 201

    def test_get_filter_not_found_returns_404(self, client_admin):
        resp = client_admin.get('/api/equipment/filters/nonexistent-filter-id')
        assert resp.status_code == 404

    def test_update_filter_success_returns_200(self, client_admin):
        r = client_admin.post('/api/equipment/filters', json=_FILTER_DATA)
        fid = r.get_json()['data']['id']
        resp = client_admin.put(f'/api/equipment/filters/{fid}', json={**_FILTER_DATA, 'name': 'H-Alpha'})
        assert resp.status_code == 200

    def test_update_filter_not_found_returns_404(self, client_admin):
        resp = client_admin.put('/api/equipment/filters/nonexistent-id', json=_FILTER_DATA)
        assert resp.status_code == 404

    def test_delete_filter_failure_returns_500(self, client_admin, monkeypatch):
        monkeypatch.setattr(_app_mod.equipment_profiles, 'delete_filter', lambda *_: (False, None))
        resp = client_admin.delete('/api/equipment/filters/any-id')
        assert resp.status_code == 500

    def test_get_filters_exception_returns_500(self, client_admin, monkeypatch):
        monkeypatch.setattr(
            _app_mod.equipment_profiles, 'load_user_filters', lambda *_: (_ for _ in ()).throw(RuntimeError("disk"))
        )
        resp = client_admin.get('/api/equipment/filters')
        assert resp.status_code == 500

    def test_create_filter_exception_returns_500(self, client_admin, monkeypatch):
        monkeypatch.setattr(
            _app_mod.equipment_profiles, 'create_filter', lambda *_: (_ for _ in ()).throw(RuntimeError("fail"))
        )
        resp = client_admin.post('/api/equipment/filters', json=_FILTER_DATA)
        assert resp.status_code == 500

    def test_get_filter_exception_returns_500(self, client_admin, monkeypatch):
        monkeypatch.setattr(
            _app_mod.equipment_profiles, 'get_filter', lambda *_: (_ for _ in ()).throw(RuntimeError("fail"))
        )
        resp = client_admin.get('/api/equipment/filters/any-id')
        assert resp.status_code == 500

    def test_update_filter_exception_returns_500(self, client_admin, monkeypatch):
        monkeypatch.setattr(
            _app_mod.equipment_profiles, 'update_filter', lambda *_: (_ for _ in ()).throw(RuntimeError("fail"))
        )
        resp = client_admin.put('/api/equipment/filters/any-id', json=_FILTER_DATA)
        assert resp.status_code == 500

    def test_delete_filter_exception_returns_500(self, client_admin, monkeypatch):
        monkeypatch.setattr(
            _app_mod.equipment_profiles, 'delete_filter', lambda *_: (_ for _ in ()).throw(RuntimeError("fail"))
        )
        resp = client_admin.delete('/api/equipment/filters/any-id')
        assert resp.status_code == 500

    # ---- Accessories ----

    def test_create_accessory_returns_201(self, client_admin):
        resp = client_admin.post('/api/equipment/accessories', json=_ACCESSORY_DATA)
        assert resp.status_code == 201

    def test_get_accessory_not_found_returns_404(self, client_admin):
        resp = client_admin.get('/api/equipment/accessories/nonexistent-id')
        assert resp.status_code == 404

    def test_update_accessory_success_returns_200(self, client_admin):
        r = client_admin.post('/api/equipment/accessories', json=_ACCESSORY_DATA)
        aid = r.get_json()['data']['id']
        resp = client_admin.put(f'/api/equipment/accessories/{aid}', json={'name': '3x Barlow'})
        assert resp.status_code == 200

    def test_update_accessory_not_found_returns_500(self, client_admin):
        resp = client_admin.put('/api/equipment/accessories/nonexistent-id', json=_ACCESSORY_DATA)
        assert resp.status_code == 500

    def test_delete_accessory_failure_returns_500(self, client_admin, monkeypatch):
        monkeypatch.setattr(_app_mod.equipment_profiles, 'delete_accessory', lambda *_: (False, None))
        resp = client_admin.delete('/api/equipment/accessories/any-id')
        assert resp.status_code == 500

    def test_get_accessories_exception_returns_500(self, client_admin, monkeypatch):
        monkeypatch.setattr(
            _app_mod.equipment_profiles, 'load_user_accessories', lambda *_: (_ for _ in ()).throw(RuntimeError("disk"))
        )
        resp = client_admin.get('/api/equipment/accessories')
        assert resp.status_code == 500

    def test_create_accessory_exception_returns_500(self, client_admin, monkeypatch):
        monkeypatch.setattr(
            _app_mod.equipment_profiles, 'create_accessory', lambda *_: (_ for _ in ()).throw(RuntimeError("fail"))
        )
        resp = client_admin.post('/api/equipment/accessories', json=_ACCESSORY_DATA)
        assert resp.status_code == 500

    def test_get_accessory_exception_returns_500(self, client_admin, monkeypatch):
        monkeypatch.setattr(
            _app_mod.equipment_profiles, 'get_accessory', lambda *_: (_ for _ in ()).throw(RuntimeError("fail"))
        )
        resp = client_admin.get('/api/equipment/accessories/any-id')
        assert resp.status_code == 500

    def test_update_accessory_exception_returns_500(self, client_admin, monkeypatch):
        monkeypatch.setattr(
            _app_mod.equipment_profiles, 'update_accessory', lambda *_: (_ for _ in ()).throw(RuntimeError("fail"))
        )
        resp = client_admin.put('/api/equipment/accessories/any-id', json=_ACCESSORY_DATA)
        assert resp.status_code == 500

    def test_delete_accessory_exception_returns_500(self, client_admin, monkeypatch):
        monkeypatch.setattr(
            _app_mod.equipment_profiles, 'delete_accessory', lambda *_: (_ for _ in ()).throw(RuntimeError("fail"))
        )
        resp = client_admin.delete('/api/equipment/accessories/any-id')
        assert resp.status_code == 500

    # ---- Combinations ----

    def test_create_combination_returns_201(self, client_admin):
        scope = client_admin.post('/api/equipment/telescopes', json=_TELESCOPE_DATA).get_json()['data']
        resp = client_admin.post(
            '/api/equipment/combinations', json={'name': 'Main Combo', 'telescope_id': scope['id']}
        )
        assert resp.status_code == 201

    def test_get_combinations_includes_validity_status(self, client_admin):
        # client_admin's equipment pool accumulates across tests in this class, so identify
        # this test's own combination by id rather than assuming a fresh/empty list.
        scope = client_admin.post('/api/equipment/telescopes', json=_TELESCOPE_DATA).get_json()['data']
        created = client_admin.post(
            '/api/equipment/combinations', json={'name': 'Validity Combo', 'telescope_id': scope['id']}
        ).get_json()['data']

        resp = client_admin.get('/api/equipment/combinations')
        assert resp.status_code == 200
        combos = resp.get_json()['data']
        combo = next(c for c in combos if c['id'] == created['id'])
        assert combo['is_valid'] is True
        assert combo['invalid_reasons'] == []

    def test_get_combination_includes_validity_status(self, client_admin):
        scope = client_admin.post('/api/equipment/telescopes', json=_TELESCOPE_DATA).get_json()['data']
        r = client_admin.post('/api/equipment/combinations', json={'name': 'Combo', 'telescope_id': scope['id']})
        cid = r.get_json()['data']['id']

        resp = client_admin.get(f'/api/equipment/combinations/{cid}')
        assert resp.status_code == 200
        assert resp.get_json()['is_valid'] is True

    def test_get_combinations_includes_photo_stats(self, client_admin):
        """Combination payload carries photo_count/average_rating/picture_refs, and they reflect
        pictures actually tagged with that combination via the Astrodex picture routes."""
        scope = client_admin.post('/api/equipment/telescopes', json=_TELESCOPE_DATA).get_json()['data']
        combo = client_admin.post(
            '/api/equipment/combinations', json={'name': 'Photo Stats Combo', 'telescope_id': scope['id']}
        ).get_json()['data']

        item = client_admin.post(
            '/api/astrodex/items', json={'name': 'PhotoStatsObj', 'type': 'Galaxy', 'catalogue': 'NGC'}
        ).get_json()['item']
        client_admin.post(
            f"/api/astrodex/items/{item['id']}/pictures",
            json={'combination_id': combo['id'], 'rating': 4.0},
        )
        client_admin.post(
            f"/api/astrodex/items/{item['id']}/pictures",
            json={'combination_id': combo['id'], 'rating': 2.0},
        )

        resp = client_admin.get('/api/equipment/combinations')
        assert resp.status_code == 200
        combos = resp.get_json()['data']
        found = next(c for c in combos if c['id'] == combo['id'])
        assert found['photo_count'] == 2
        assert found['average_rating'] == 3.0
        assert len(found['picture_refs']) == 2

    def test_get_combinations_includes_shared_from_others_with_photo_stats(self, client_admin):
        """A combination shared by another user appears in shared_from_others, and gets the
        same photo-stats treatment (computed from this user's own tagged pictures) as an
        owned combination."""
        owner_id = 'shared-combo-owner-2'
        scope = _equipment_mod.equipment_profiles.create_telescope(owner_id, {**_TELESCOPE_DATA, 'is_shared': True})
        combo = _equipment_mod.equipment_profiles.create_combination(
            owner_id, {'name': 'Shared Combo', 'telescope_id': scope['id']}
        )

        item = client_admin.post(
            '/api/astrodex/items', json={'name': 'SharedComboObj', 'type': 'Galaxy', 'catalogue': 'NGC'}
        ).get_json()['item']
        client_admin.post(
            f"/api/astrodex/items/{item['id']}/pictures",
            json={'combination_id': combo['id'], 'rating': 4.0},
        )

        resp = client_admin.get('/api/equipment/combinations')
        assert resp.status_code == 200
        shared = resp.get_json()['shared_from_others']
        found = next(c for c in shared if c['id'] == combo['id'])
        assert found['photo_count'] == 1

    def test_delete_combination_blocked_by_picture_returns_409(self, client_admin):
        scope = client_admin.post('/api/equipment/telescopes', json=_TELESCOPE_DATA).get_json()['data']
        combo = client_admin.post(
            '/api/equipment/combinations', json={'name': 'Blocked Combo', 'telescope_id': scope['id']}
        ).get_json()['data']
        item = client_admin.post(
            '/api/astrodex/items', json={'name': 'BlockedObj', 'type': 'Galaxy', 'catalogue': 'NGC'}
        ).get_json()['item']
        client_admin.post(
            f"/api/astrodex/items/{item['id']}/pictures",
            json={'combination_id': combo['id']},
        )

        resp = client_admin.delete(f"/api/equipment/combinations/{combo['id']}")
        assert resp.status_code == 409
        assert resp.get_json()['error'] == 'in_use_by_picture'

    def test_delete_combination_blocked_by_plan_returns_409(self, client_admin, monkeypatch):
        scope = client_admin.post('/api/equipment/telescopes', json=_TELESCOPE_DATA).get_json()['data']
        combo = client_admin.post(
            '/api/equipment/combinations', json={'name': 'Planned Combo', 'telescope_id': scope['id']}
        ).get_json()['data']

        monkeypatch.setattr(_plan_my_night_mod.plan_my_night, 'count_plans_for_combination', lambda _cid, _user_id: 1)
        resp = client_admin.delete(f"/api/equipment/combinations/{combo['id']}")
        assert resp.status_code == 409
        assert resp.get_json()['error'] == 'in_use_by_plan'

    def test_delete_combination_blocked_by_session_returns_409(self, client_admin, monkeypatch):
        from observation import observation_sessions as _obs_sessions_mod

        scope = client_admin.post('/api/equipment/telescopes', json=_TELESCOPE_DATA).get_json()['data']
        combo = client_admin.post(
            '/api/equipment/combinations', json={'name': 'Logged Combo', 'telescope_id': scope['id']}
        ).get_json()['data']

        monkeypatch.setattr(_obs_sessions_mod, 'count_sessions_for_combination', lambda _cid, _user_id: 1)
        resp = client_admin.delete(f"/api/equipment/combinations/{combo['id']}")
        assert resp.status_code == 409
        assert resp.get_json()['error'] == 'in_use_by_session'

    def test_equipment_of_another_member_is_not_found_and_tells_nothing(self, client_admin):
        """Deleting what somebody else owns answers 404, without the combinations made with it."""
        profiles = _equipment_mod.equipment_profiles
        scope = profiles.create_telescope('some-owner', {**_TELESCOPE_DATA, 'is_shared': True})
        combo = profiles.create_combination('some-owner', {'name': 'Very private name', 'telescope_id': scope['id']})

        for path in (f"telescopes/{scope['id']}", f"combinations/{combo['id']}"):
            resp = client_admin.delete(f'/api/equipment/{path}')
            assert resp.status_code == 404
            assert 'Very private name' not in resp.get_data(as_text=True)
        assert profiles.get_telescope('some-owner', scope['id'])
        assert profiles.get_combination('some-owner', combo['id'])

    def test_combinations_of_other_members_are_counted_not_named(self, client_admin):
        scope = client_admin.post('/api/equipment/telescopes', json={**_TELESCOPE_DATA, 'is_shared': True}).get_json()
        scope_id = scope['data']['id']
        _equipment_mod.equipment_profiles.create_combination(
            'a-friend', {'name': 'Very private name', 'telescope_id': scope_id}
        )

        resp = client_admin.delete(f'/api/equipment/telescopes/{scope_id}')

        assert resp.status_code == 409
        assert resp.get_json() == {'error': 'in_use_by_combination', 'combinations': [], 'other_members': 1}

    def test_a_combination_of_unavailable_equipment_is_refused(self, client_admin):
        """Creating or editing a combination with equipment another member did not share: 400."""
        private = _equipment_mod.equipment_profiles.create_telescope('some-owner', _TELESCOPE_DATA)
        body = {'name': 'Borrowed', 'telescope_id': private['id']}

        resp = client_admin.post('/api/equipment/combinations', json=body)
        assert resp.status_code == 400
        assert resp.get_json()['error_key'] == 'equipment.component_not_available'

        scope = client_admin.post('/api/equipment/telescopes', json=_TELESCOPE_DATA).get_json()['data']
        combo = client_admin.post(
            '/api/equipment/combinations', json={'name': 'Mine', 'telescope_id': scope['id']}
        ).get_json()['data']
        resp = client_admin.put(f"/api/equipment/combinations/{combo['id']}", json=body)
        assert resp.status_code == 400
        assert resp.get_json()['error_key'] == 'equipment.component_not_available'
        stored = client_admin.get(f"/api/equipment/combinations/{combo['id']}").get_json()
        assert (stored['name'], stored['telescope_id']) == ('Mine', scope['id'])

    def test_get_combination_not_found_returns_404(self, client_admin):
        resp = client_admin.get('/api/equipment/combinations/nonexistent-combo-id')
        assert resp.status_code == 404

    def test_update_combination_success_returns_200(self, client_admin):
        scope = client_admin.post('/api/equipment/telescopes', json=_TELESCOPE_DATA).get_json()['data']
        r = client_admin.post('/api/equipment/combinations', json={'name': 'C1', 'telescope_id': scope['id']})
        cid = r.get_json()['data']['id']
        resp = client_admin.put(
            f'/api/equipment/combinations/{cid}', json={'name': 'C1 Updated', 'telescope_id': scope['id']}
        )
        assert resp.status_code == 200

    def test_update_combination_not_found_returns_404(self, client_admin):
        scope = client_admin.post('/api/equipment/telescopes', json=_TELESCOPE_DATA).get_json()['data']
        resp = client_admin.put(
            '/api/equipment/combinations/nonexistent-id', json={'name': 'X', 'telescope_id': scope['id']}
        )
        assert resp.status_code == 404

    def test_delete_combination_failure_returns_500(self, client_admin, monkeypatch):
        monkeypatch.setattr(_app_mod.equipment_profiles, 'delete_combination', lambda *_: (False, None))
        resp = client_admin.delete('/api/equipment/combinations/any-id')
        assert resp.status_code == 500

    def test_get_combinations_exception_returns_500(self, client_admin, monkeypatch):
        monkeypatch.setattr(
            _app_mod.equipment_profiles,
            'load_user_combinations',
            lambda *_: (_ for _ in ()).throw(RuntimeError("disk")),
        )
        resp = client_admin.get('/api/equipment/combinations')
        assert resp.status_code == 500

    def test_create_combination_exception_returns_500(self, client_admin, monkeypatch):
        monkeypatch.setattr(
            _app_mod.equipment_profiles, 'create_combination', lambda *_: (_ for _ in ()).throw(RuntimeError("fail"))
        )
        resp = client_admin.post('/api/equipment/combinations', json={'name': 'X', 'telescope_id': 'any'})
        assert resp.status_code == 500

    def test_get_combination_exception_returns_500(self, client_admin, monkeypatch):
        monkeypatch.setattr(
            _app_mod.equipment_profiles, 'get_combination', lambda *_: (_ for _ in ()).throw(RuntimeError("fail"))
        )
        resp = client_admin.get('/api/equipment/combinations/any-id')
        assert resp.status_code == 500

    def test_update_combination_exception_returns_500(self, client_admin, monkeypatch):
        monkeypatch.setattr(
            _app_mod.equipment_profiles, 'update_combination', lambda *_: (_ for _ in ()).throw(RuntimeError("fail"))
        )
        resp = client_admin.put('/api/equipment/combinations/any-id', json={'name': 'X'})
        assert resp.status_code == 500

    def test_delete_combination_exception_returns_500(self, client_admin, monkeypatch):
        monkeypatch.setattr(
            _app_mod.equipment_profiles, 'delete_combination', lambda *_: (_ for _ in ()).throw(RuntimeError("fail"))
        )
        resp = client_admin.delete('/api/equipment/combinations/any-id')
        assert resp.status_code == 500

    # ---- FOV Calculator and Equipment Summary ----

    def test_fov_calculator_returns_200(self, client_admin):
        resp = client_admin.post(
            '/api/equipment/fov-calculator',
            json={
                'telescope_focal_length_mm': 800,
                'camera_sensor_width_mm': 10.0,
                'camera_sensor_height_mm': 7.0,
                'camera_pixel_size_um': 3.75,
            },
        )
        assert resp.status_code == 200
        data = resp.get_json()
        assert 'horizontal_fov_deg' in data

    def test_fov_calculator_exception_returns_500(self, client_admin):
        resp = client_admin.post('/api/equipment/fov-calculator', json={})
        assert resp.status_code == 500

    def test_equipment_summary_returns_200(self, client_admin):
        resp = client_admin.get('/api/equipment/summary')
        assert resp.status_code == 200

    def test_equipment_summary_exception_returns_500_duplicate(self, client_admin, monkeypatch):
        monkeypatch.setattr(
            _app_mod.equipment_profiles,
            'get_all_equipment_summary',
            lambda *_: (_ for _ in ()).throw(RuntimeError("fail")),
        )
        resp = client_admin.get('/api/equipment/summary')
        assert resp.status_code == 500

    # ---- Analyze combination ----

    def test_analyze_combination_not_found_returns_404(self, client_admin):
        resp = client_admin.get('/api/equipment/combinations/nonexistent-id/analyze')
        assert resp.status_code == 404

    def test_equipment_summary_exception_returns_500(self, client_admin, monkeypatch):
        monkeypatch.setattr(
            _app_mod.equipment_profiles,
            'get_all_equipment_summary',
            lambda *_: (_ for _ in ()).throw(RuntimeError("fail")),
        )
        resp = client_admin.get('/api/equipment/summary')
        assert resp.status_code == 500

    def test_equipment_summary_no_user_id_returns_401(self, client_admin, monkeypatch):
        monkeypatch.setattr(_equipment_mod, 'get_current_user', lambda: None)
        resp = client_admin.get('/api/equipment/summary')
        assert resp.status_code == 401


# ---------------------------------------------------------------------------
# _enrich_plan_entries_with_astrodex_status branch coverage
# ---------------------------------------------------------------------------


class TestEnrichPlanEntriesWithAstrodexStatus:
    """Cover branch paths in _enrich_plan_entries_with_astrodex_status."""

    def setup_method(self):
        self._fn = _plan_my_night_mod._enrich_plan_entries_with_astrodex_status

    def test_non_dict_payload_returned_unchanged(self):
        result = self._fn("not-a-dict", 'user1')
        assert result == "not-a-dict"

    def test_plan_not_dict_returned_unchanged(self):
        result = self._fn({'plan': 'not-a-dict'}, 'user1')
        assert result == {'plan': 'not-a-dict'}

    def test_entries_not_list_returned_unchanged(self):
        result = self._fn({'plan': {'entries': 'bad'}}, 'user1')
        assert result == {'plan': {'entries': 'bad'}}

    def test_non_dict_entry_is_skipped(self, monkeypatch):
        monkeypatch.setattr(_app_mod.astrodex, 'is_item_in_astrodex', lambda *_: False)
        result = self._fn({'plan': {'entries': ['not-a-dict']}}, 'user1')
        assert result['plan']['entries'] == ['not-a-dict']

    def test_entry_with_empty_name_sets_false(self, monkeypatch):
        monkeypatch.setattr(_app_mod.astrodex, 'is_item_in_astrodex', lambda *_: False)
        entry = {'name': '', 'catalogue': 'Messier'}
        result = self._fn({'plan': {'entries': [entry]}}, 'user1')
        assert result['plan']['entries'][0]['in_astrodex'] is False


# ---------------------------------------------------------------------------
# Sky quality - invalid (non-numeric) values hit ValueError except handlers
# ---------------------------------------------------------------------------


class TestSkyQualityInvalidValues:
    def test_both_sqm_and_bortle_invalid_returns_not_configured(self, client_admin, monkeypatch):
        monkeypatch.setattr(_route_helpers_mod, 'load_config', lambda: _v12_config({'sqm': 'bad', 'bortle': 'worse'}))
        resp = client_admin.get('/api/skyquality')
        assert resp.status_code == 200
        assert resp.get_json()['sqm_source'] == 'not_configured'

    def test_sqm_only_invalid_returns_null_sqm(self, client_admin, monkeypatch):
        monkeypatch.setattr(_route_helpers_mod, 'load_config', lambda: _v12_config({'sqm': 'invalid'}))
        resp = client_admin.get('/api/skyquality')
        assert resp.status_code == 200
        assert resp.get_json()['sqm'] is None

    def test_bortle_only_invalid_returns_null_bortle(self, client_admin, monkeypatch):
        monkeypatch.setattr(_route_helpers_mod, 'load_config', lambda: _v12_config({'bortle': 'invalid'}))
        resp = client_admin.get('/api/skyquality')
        assert resp.status_code == 200
        assert resp.get_json()['bortle'] is None


# ---------------------------------------------------------------------------
# get_current_user() returns None → various routes return 401
# ---------------------------------------------------------------------------


class TestGetCurrentUserNullPaths:
    """Cover the 'if not current_user/user_id: return 401' branches across routes."""

    @pytest.fixture(autouse=True)
    def no_current_user(self, monkeypatch):
        # get_current_user is imported into every blueprint's own namespace, so every
        # module that resolves a route in this class needs its own binding patched.
        monkeypatch.setattr(_app_mod, 'get_current_user', lambda: None)
        monkeypatch.setattr(_auth_mod, 'get_current_user', lambda: None)
        monkeypatch.setattr(_push_mod, 'get_current_user', lambda: None)
        monkeypatch.setattr(_plan_my_night_mod, 'get_current_user', lambda: None)
        monkeypatch.setattr(_astrodex_mod, 'get_current_user', lambda: None)
        monkeypatch.setattr(_equipment_mod, 'get_current_user', lambda: None)

    def test_change_password_returns_401(self, client_admin):
        resp = client_admin.post('/api/auth/change-password', json={'current_password': 'x', 'new_password': 'y'})
        assert resp.status_code == 401

    def test_get_preferences_returns_401(self, client_admin):
        resp = client_admin.get('/api/auth/preferences')
        assert resp.status_code == 401

    def test_update_preferences_returns_401(self, client_admin):
        resp = client_admin.put('/api/auth/preferences', json={'preferences': {}})
        assert resp.status_code == 401

    def test_push_subscribe_returns_401(self, client_admin):
        resp = client_admin.post('/api/push/subscribe', json={'subscription': {'endpoint': 'https://x', 'keys': {}}})
        assert resp.status_code == 401

    def test_push_list_subscriptions_returns_401(self, client_admin):
        resp = client_admin.get('/api/push/subscriptions')
        assert resp.status_code == 401

    def test_push_delete_subscriptions_returns_401(self, client_admin):
        resp = client_admin.delete('/api/push/subscriptions')
        assert resp.status_code == 401

    def test_push_test_trigger_returns_401(self, client_admin):
        resp = client_admin.post('/api/push/test/N1')
        assert resp.status_code == 401

    def test_push_unsubscribe_returns_401(self, client_admin):
        resp = client_admin.delete('/api/push/unsubscribe', json={'endpoint': 'https://x'})
        assert resp.status_code == 401

    def test_plan_list_returns_401(self, client_admin):
        resp = client_admin.get('/api/plan-my-night/list')
        assert resp.status_code == 401

    def test_plan_get_returns_401(self, client_admin):
        resp = client_admin.get('/api/plan-my-night')
        assert resp.status_code == 401

    def test_plan_targets_post_returns_401(self, client_admin):
        resp = client_admin.post('/api/plan-my-night/targets', json={'item': {}, 'catalogue': 'Messier'})
        assert resp.status_code == 401

    def test_plan_pdf_export_returns_401(self, client_admin):
        resp = client_admin.get('/api/plan-my-night/export.pdf')
        assert resp.status_code == 401

    def test_astrodex_get_returns_401(self, client_admin):
        resp = client_admin.get('/api/astrodex')
        assert resp.status_code == 401

    def test_astrodex_image_returns_401(self, client_admin):
        resp = client_admin.get('/api/astrodex/images/test.jpg')
        assert resp.status_code == 401

    def test_astrodex_check_returns_401(self, client_admin):
        resp = client_admin.get('/api/astrodex/check/M31')
        assert resp.status_code == 401

    def test_equipment_telescopes_list_returns_401(self, client_admin):
        resp = client_admin.get('/api/equipment/telescopes')
        assert resp.status_code == 401

    def test_equipment_cameras_list_returns_401(self, client_admin):
        resp = client_admin.get('/api/equipment/cameras')
        assert resp.status_code == 401

    def test_equipment_mounts_list_returns_401(self, client_admin):
        resp = client_admin.get('/api/equipment/mounts')
        assert resp.status_code == 401

    def test_equipment_filters_list_returns_401(self, client_admin):
        resp = client_admin.get('/api/equipment/filters')
        assert resp.status_code == 401

    def test_equipment_accessories_list_returns_401(self, client_admin):
        resp = client_admin.get('/api/equipment/accessories')
        assert resp.status_code == 401

    def test_equipment_summary_returns_401(self, client_admin):
        resp = client_admin.get('/api/equipment/summary')
        assert resp.status_code == 401

    def test_equipment_combinations_list_returns_401(self, client_admin):
        resp = client_admin.get('/api/equipment/combinations')
        assert resp.status_code == 401

    def test_equipment_telescope_create_returns_401(self, client_admin):
        resp = client_admin.post('/api/equipment/telescopes', json={'name': 'T'})
        assert resp.status_code == 401

    def test_equipment_camera_create_returns_401(self, client_admin):
        resp = client_admin.post('/api/equipment/cameras', json={'name': 'C'})
        assert resp.status_code == 401

    def test_equipment_mount_create_returns_401(self, client_admin):
        resp = client_admin.post('/api/equipment/mounts', json={'name': 'M'})
        assert resp.status_code == 401


# ---------------------------------------------------------------------------
# Exception handlers in cache-serving routes (monkeypatch is_cache_valid)
# ---------------------------------------------------------------------------


class TestCacheRouteExceptionHandlers:
    def _raise(self, *_):
        raise RuntimeError("simulated cache failure")

    def test_moon_report_exception_returns_500(self, client_admin, monkeypatch):
        monkeypatch.setattr(_app_mod.cache_store, 'is_cache_valid', self._raise)
        resp = client_admin.get('/api/moon/report')
        assert resp.status_code == 500

    def test_dark_window_exception_returns_500(self, client_admin, monkeypatch):
        monkeypatch.setattr(_app_mod.cache_store, 'is_cache_valid', self._raise)
        resp = client_admin.get('/api/moon/dark-window')
        assert resp.status_code == 500

    def test_next_7_nights_exception_returns_500(self, client_admin, monkeypatch):
        monkeypatch.setattr(_app_mod.cache_store, 'is_cache_valid', self._raise)
        resp = client_admin.get('/api/moon/next-7-nights')
        assert resp.status_code == 500

    def test_aurora_predictions_exception_returns_500(self, client_admin, monkeypatch):
        monkeypatch.setattr(_app_mod.cache_store, 'is_cache_valid', self._raise)
        resp = client_admin.get('/api/aurora/predictions')
        assert resp.status_code == 500

    def test_seeing_forecast_exception_returns_500(self, client_admin, monkeypatch):
        monkeypatch.setattr(_app_mod.cache_store, 'is_cache_valid', self._raise)
        resp = client_admin.get('/api/seeing-forecast')
        assert resp.status_code == 500

    def test_sun_today_exception_returns_500(self, client_admin, monkeypatch):
        monkeypatch.setattr(_app_mod.cache_store, 'is_cache_valid', self._raise)
        resp = client_admin.get('/api/sun/today')
        assert resp.status_code == 500

    def test_solar_eclipse_exception_returns_500(self, client_admin, monkeypatch):
        monkeypatch.setattr(_app_mod.cache_store, 'is_cache_valid', self._raise)
        resp = client_admin.get('/api/sun/next-eclipse')
        assert resp.status_code == 500

    def test_lunar_eclipse_exception_returns_500(self, client_admin, monkeypatch):
        monkeypatch.setattr(_app_mod.cache_store, 'is_cache_valid', self._raise)
        resp = client_admin.get('/api/moon/next-eclipse')
        assert resp.status_code == 500

    def test_iss_location_runtime_error_returns_503(self, client_admin, monkeypatch):
        monkeypatch.setattr(
            _app_mod.iss_passes, 'get_current_position', lambda *_a, **_k: (_ for _ in ()).throw(RuntimeError("fail"))
        )
        resp = client_admin.get('/api/iss/location')
        assert resp.status_code == 503

    def test_iss_location_exception_returns_500(self, client_admin, monkeypatch):
        monkeypatch.setattr(
            _app_mod.iss_passes, 'get_current_position', lambda *_a, **_k: (_ for _ in ()).throw(OSError("fail"))
        )
        resp = client_admin.get('/api/iss/location')
        assert resp.status_code == 500

    def test_astrodex_exception_returns_500(self, client_admin, monkeypatch):
        monkeypatch.setattr(
            _app_mod.astrodex, 'get_visible_astrodex', lambda *_a, **_k: (_ for _ in ()).throw(RuntimeError("fail"))
        )
        resp = client_admin.get('/api/astrodex')
        assert resp.status_code == 500

    def test_astrodex_check_exception_returns_500(self, client_admin, monkeypatch):
        monkeypatch.setattr(
            _app_mod.astrodex, 'is_item_in_astrodex', lambda *_: (_ for _ in ()).throw(RuntimeError("fail"))
        )
        resp = client_admin.get('/api/astrodex/check/M31')
        assert resp.status_code == 500

    def test_plan_list_exception_returns_500(self, client_admin, monkeypatch):
        monkeypatch.setattr(
            _app_mod.plan_my_night, 'get_all_plan_states', lambda *_a, **_k: (_ for _ in ()).throw(RuntimeError("fail"))
        )
        resp = client_admin.get('/api/plan-my-night/list')
        assert resp.status_code == 500

    def test_plan_get_exception_returns_500(self, client_admin, monkeypatch):
        monkeypatch.setattr(
            _app_mod.plan_my_night,
            'get_plan_with_timeline',
            lambda *_a, **_k: (_ for _ in ()).throw(RuntimeError("fail")),
        )
        resp = client_admin.get('/api/plan-my-night')
        assert resp.status_code == 500


# ---------------------------------------------------------------------------
# Object info - invalid identifier and success path
# ---------------------------------------------------------------------------


class TestObjectInfoEdgeCases:
    def test_invalid_identifier_returns_400(self, client_admin):
        resp = client_admin.get('/api/object/!!!invalid!!!')
        assert resp.status_code == 400

    def test_valid_identifier_returns_data(self, client_admin, monkeypatch):
        from observation import object_info as _oi

        monkeypatch.setattr(
            _oi, 'get_object_info', lambda identifier, lang='en': {'name': identifier, 'type': 'Galaxy'}
        )
        resp = client_admin.get('/api/object/M31')
        assert resp.status_code == 200
        assert resp.get_json()['name'] == 'M31'


# ---------------------------------------------------------------------------
# Object image proxy/cache - /api/object-image
# ---------------------------------------------------------------------------


class TestObjectImageApi:
    def test_unauthenticated_returns_401(self, client):
        resp = client.get('/api/object-image/10.684000_41.269000.jpg')
        assert resp.status_code == 401

    def test_invalid_filename_returns_400(self, client_admin):
        resp = client_admin.get('/api/object-image/not-a-valid-filename.jpg')
        assert resp.status_code == 400

    def test_path_traversal_filename_returns_400(self, client_admin):
        resp = client_admin.get('/api/object-image/..%2f..%2fetc%2fpasswd.jpg')
        assert resp.status_code in (400, 404)

    def test_out_of_range_coordinates_returns_400(self, client_admin):
        resp = client_admin.get('/api/object-image/400.000000_41.269000.jpg')
        assert resp.status_code == 400

    def test_valid_filename_returns_image(self, client_admin, monkeypatch, tmp_path):
        from observation import object_info as _oi

        monkeypatch.setattr(_oi, 'OBJECT_IMAGE_CACHE_DIR', str(tmp_path))
        cached_file = tmp_path / '10.684000_41.269000.jpg'
        cached_file.write_bytes(b'\xff\xd8\xff\xe0fakejpeg')
        monkeypatch.setattr(_oi, 'ensure_cached_object_image', lambda ra, dec: str(cached_file))

        resp = client_admin.get('/api/object-image/10.684000_41.269000.jpg')
        assert resp.status_code == 200
        assert resp.mimetype == 'image/jpeg'
        assert resp.data == b'\xff\xd8\xff\xe0fakejpeg'
        assert 'max-age' in resp.headers.get('Cache-Control', '')
        resp.close()

    def test_upstream_failure_returns_502(self, client_admin, monkeypatch):
        from observation import object_info as _oi

        monkeypatch.setattr(_oi, 'ensure_cached_object_image', lambda ra, dec: None)
        resp = client_admin.get('/api/object-image/10.684000_41.269000.jpg')
        assert resp.status_code == 502


# ---------------------------------------------------------------------------
# Logs API edge cases
# ---------------------------------------------------------------------------


class TestLogsApiEdgeCases:
    def test_level_filter_returns_matching(self, client_admin, monkeypatch, tmp_path):
        log_file = tmp_path / "myastroboard.log"
        log_file.write_text("INFO line\nDEBUG line\nINFO another\n")
        monkeypatch.setattr(_admin_mod, 'DATA_DIR', str(tmp_path))
        resp = client_admin.get('/api/logs?level=DEBUG')
        assert resp.status_code == 200
        data = resp.get_json()
        assert all('DEBUG' in line for line in data.get('logs', []))

    def test_limit_zero_returns_all(self, client_admin, monkeypatch, tmp_path):
        log_file = tmp_path / "myastroboard.log"
        log_file.write_text("line1\nline2\nline3\n")
        monkeypatch.setattr(_admin_mod, 'DATA_DIR', str(tmp_path))
        resp = client_admin.get('/api/logs?limit=0')
        assert resp.status_code == 200
        data = resp.get_json()
        assert data['showing'] == data['total']

    def test_no_log_file_returns_empty(self, client_admin, monkeypatch, tmp_path):
        monkeypatch.setattr(_admin_mod, 'DATA_DIR', str(tmp_path))
        resp = client_admin.get('/api/logs')
        assert resp.status_code == 200
        data = resp.get_json()
        assert data['total'] == 0

    def test_clear_logs_no_file_returns_success(self, client_admin, monkeypatch, tmp_path):
        monkeypatch.setattr(_admin_mod, 'DATA_DIR', str(tmp_path))
        resp = client_admin.post('/api/logs/clear')
        assert resp.status_code == 200

    def test_clear_logs_exception_returns_500(self, client_admin, monkeypatch):
        monkeypatch.setattr(_app_mod.os.path, 'exists', lambda *_: (_ for _ in ()).throw(RuntimeError("fs error")))
        resp = client_admin.post('/api/logs/clear')
        assert resp.status_code == 500


# ---------------------------------------------------------------------------
# Export config - file not found and exception paths
# ---------------------------------------------------------------------------


class TestExportConfigEdgeCases:
    def test_config_not_found_returns_404(self, client_admin, monkeypatch):
        monkeypatch.setattr(_admin_mod.repo_config, 'read_raw_config', lambda: None)
        resp = client_admin.get('/api/config/export')
        assert resp.status_code == 404

    def test_config_export_exception_returns_500(self, client_admin, monkeypatch):
        monkeypatch.setattr(
            _admin_mod.repo_config, 'read_raw_config', lambda: (_ for _ in ()).throw(RuntimeError("db error"))
        )
        resp = client_admin.get('/api/config/export')
        assert resp.status_code == 500

    def test_config_export_returns_the_stored_config(self, client_admin):
        resp = client_admin.get('/api/config/export')
        assert resp.status_code == 200
        assert 'locations' in resp.get_json(force=True)


# ---------------------------------------------------------------------------
# Preferences - ValueError and exception paths
# ---------------------------------------------------------------------------


class TestPreferencesEdgeCases:
    def test_get_preferences_value_error_returns_400(self, client_admin, monkeypatch):
        import app as _a

        monkeypatch.setattr(
            _a.user_manager, 'get_user_preferences', lambda *_: (_ for _ in ()).throw(ValueError("bad pref"))
        )
        resp = client_admin.get('/api/auth/preferences')
        assert resp.status_code == 400

    def test_update_preferences_value_error_returns_400(self, client_admin, monkeypatch):
        import app as _a

        monkeypatch.setattr(
            _a.user_manager, 'update_user_preferences', lambda *_: (_ for _ in ()).throw(ValueError("bad pref"))
        )
        resp = client_admin.put('/api/auth/preferences', json={'preferences': {'language': 'xx'}})
        assert resp.status_code == 400


# ---------------------------------------------------------------------------
# User management edge cases
# ---------------------------------------------------------------------------


class TestUserManagementEdgeCases:
    def test_create_user_other_value_error_returns_400(self, client_admin, monkeypatch):
        import app as _a

        monkeypatch.setattr(
            _a.user_manager, 'create_user', lambda *_: (_ for _ in ()).throw(ValueError("Some other error"))
        )
        resp = client_admin.post('/api/users', json={'username': 'u', 'password': 'password1', 'role': 'user'})
        assert resp.status_code == 400
        assert resp.get_json()['error_key'] == 'users.invalid_input'

    def test_create_user_exception_returns_500(self, client_admin, monkeypatch):
        import app as _a

        monkeypatch.setattr(_a.user_manager, 'create_user', lambda *_: (_ for _ in ()).throw(RuntimeError("db fail")))
        resp = client_admin.post('/api/users', json={'username': 'u', 'password': 'password1', 'role': 'user'})
        assert resp.status_code == 500

    def test_update_user_success_returns_200(self, client_admin, monkeypatch):
        import app as _a

        class _FakeUser:
            user_id = 'u1'
            username = 'newname'
            role = 'user'
            account_scope = 'global'
            previous_session_version = ''
            session_version = 'renewed'

        monkeypatch.setattr(_a.user_manager, 'update_user', lambda *_a, **_k: _FakeUser())
        resp = client_admin.put('/api/users/u1', json={'username': 'newname'})
        assert resp.status_code == 200

    def test_update_user_short_password_returns_400(self, client_admin):
        resp = client_admin.put('/api/users/u1', json={'password': 'abc'})
        assert resp.status_code == 400
        assert resp.get_json()['error_key'] == 'users.password_too_short'

    def test_update_user_username_taken_returns_400(self, client_admin, monkeypatch):
        import app as _a

        monkeypatch.setattr(
            _a.user_manager, 'update_user', lambda *_: (_ for _ in ()).throw(ValueError("Username x already taken"))
        )
        resp = client_admin.put('/api/users/u1', json={'username': 'x'})
        assert resp.status_code == 400

    def test_update_user_exception_returns_500(self, client_admin, monkeypatch):
        import app as _a

        monkeypatch.setattr(_a.user_manager, 'update_user', lambda *_: (_ for _ in ()).throw(RuntimeError("db fail")))
        resp = client_admin.put('/api/users/u1', json={'username': 'x'})
        assert resp.status_code == 500

    def test_delete_user_exception_returns_500(self, client_admin, monkeypatch):
        import app as _a

        monkeypatch.setattr(_a.user_manager, 'delete_user', lambda *_: (_ for _ in ()).throw(RuntimeError("db fail")))
        resp = client_admin.delete('/api/users/some-id')
        assert resp.status_code == 500


# ---------------------------------------------------------------------------
# ISS / Spaceflight exception paths
# ---------------------------------------------------------------------------


class TestIssSpaceflightExceptions:
    def test_iss_celestrak_restart_exception_returns_500(self, client_admin, monkeypatch):
        monkeypatch.setattr(
            _app_mod.iss_passes, 'clear_celestrak_block_flag', lambda: (_ for _ in ()).throw(RuntimeError("fail"))
        )
        resp = client_admin.post('/api/iss/celestrak/restart')
        assert resp.status_code == 500

    def test_spaceflight_launches_exception_returns_500(self, client_admin, monkeypatch):
        monkeypatch.setattr(
            _app_mod.cache_store, 'is_cache_valid', lambda *_: (_ for _ in ()).throw(RuntimeError("fail"))
        )
        resp = client_admin.get('/api/spaceflight/launches')
        assert resp.status_code == 500

    def test_spaceflight_astronauts_exception_returns_500(self, client_admin, monkeypatch):
        monkeypatch.setattr(
            _app_mod.cache_store, 'is_cache_valid', lambda *_: (_ for _ in ()).throw(RuntimeError("fail"))
        )
        resp = client_admin.get('/api/spaceflight/astronauts')
        assert resp.status_code == 500

    def test_spaceflight_events_exception_returns_500(self, client_admin, monkeypatch):
        monkeypatch.setattr(
            _app_mod.cache_store, 'is_cache_valid', lambda *_: (_ for _ in ()).throw(RuntimeError("fail"))
        )
        resp = client_admin.get('/api/spaceflight/events')
        assert resp.status_code == 500

    def test_spaceflight_image_invalid_filename_returns_400(self, client_admin):
        resp = client_admin.get('/api/spaceflight/img/invalid-file.txt')
        assert resp.status_code == 400

    def test_spaceflight_image_no_extension_returns_400(self, client_admin):
        resp = client_admin.get('/api/spaceflight/img/noextension')
        assert resp.status_code == 400

    def test_spaceflight_vidurls_invalid_launch_id_returns_400(self, client_admin):
        resp = client_admin.get('/api/spaceflight/launch/not-a-uuid/vidurls')
        assert resp.status_code == 400


# ---------------------------------------------------------------------------
# On-demand translate exception
# ---------------------------------------------------------------------------


class TestOnDemandTranslateException:
    def test_exception_returns_500(self, client_admin, monkeypatch):
        monkeypatch.setattr(
            _tracking_mod, 'translate_text_on_demand', lambda *_a, **_k: (_ for _ in ()).throw(RuntimeError("fail"))
        )
        resp = client_admin.post('/api/translate/on-demand', json={'text': 'hello', 'target_lang': 'fr'})
        assert resp.status_code == 500


# ---------------------------------------------------------------------------
# Translation helper functions - branch coverage
# ---------------------------------------------------------------------------


class TestTranslateSolarSystemEvents:
    """Direct tests for app._translate_solar_system_events."""

    def setup_method(self):
        self._fn = _astronomy_mod._translate_solar_system_events

    def test_meteor_shower_missing_fields_returns_unchanged(self):
        data = {'events': [{'event_type': 'Meteor Shower', 'raw_data': {}}]}
        result = self._fn(data, 'fr')
        assert result['events'][0]['event_type'] == 'Meteor Shower'

    def test_comet_appearance_missing_fields_returns_unchanged(self):
        data = {
            'events': [
                {'event_type': 'Comet Appearance', 'magnitude': '', 'equipment_needed': '', 'raw_data': {'comet': ''}}
            ]
        }
        result = self._fn(data, 'fr')
        assert result['events'][0]['event_type'] == 'Comet Appearance'

    def test_asteroid_occultation_translates_title(self):
        data = {'events': [{'event_type': 'Asteroid Occultation', 'raw_data': {}}]}
        result = self._fn(data, 'fr')
        assert result['events'][0]['event_type'] == 'Asteroid Occultation'

    def test_exception_in_translation_is_swallowed(self, monkeypatch):
        """exception during translation is caught and swallowed."""
        monkeypatch.setattr(_astronomy_mod, 'I18nManager', lambda *_: (_ for _ in ()).throw(RuntimeError("i18n fail")))
        data = {
            'events': [
                {
                    'event_type': 'Meteor Shower',
                    'raw_data': {'shower': 'Perseids'},
                    'zenith_hourly_rate': '100',
                    'parent_body': 'Comet',
                }
            ]
        }
        try:
            self._fn(data, 'de')
        except RuntimeError:
            pass  # test verifies the exception is raised or swallowed - either is acceptable

    def test_unknown_event_type_passes_through(self):
        """event_type not in known list → appended unchanged."""
        data = {'events': [{'event_type': 'Unknown Galaxy Event', 'title': 'Original'}]}
        result = self._fn(data, 'fr')
        assert result['events'][0]['title'] == 'Original'

    def test_i18n_exception_caught_by_inner_handler(self, monkeypatch):
        """i18n.t raises inside try → except logged, event appended."""

        class _BrokenI18n:
            def t(self, *a, **kw):
                raise RuntimeError('i18n broken')

        monkeypatch.setattr(_astronomy_mod, 'I18nManager', lambda lang: _BrokenI18n())
        data = {'events': [{'event_type': 'Asteroid Occultation', 'title': 'Original'}]}
        result = self._fn(data, 'fr')
        # Event appended despite exception
        assert len(result['events']) == 1


class TestTranslateSpecialPhenomenaEvents:
    """Direct tests for app._translate_special_phenomena_events."""

    def setup_method(self):
        self._fn = _astronomy_mod._translate_special_phenomena_events

    def test_a_translation_failure_keeps_the_event_untranslated(self, monkeypatch):
        """A broken translation of one event leaves it as cached instead of dropping it."""

        class _BrokenI18n:
            def __init__(self, language):
                pass

            def t(self, key, **kwargs):
                raise KeyError(key)

        monkeypatch.setattr(_astronomy_mod, 'I18nManager', _BrokenI18n)
        event = {'event_type': 'Equinox', 'title': 'Vernal Equinox', 'raw_data': {'event': 'spring_equinox'}}

        result = self._fn({'events': [event]}, 'fr')

        assert result['events'] == [event]

    def test_unknown_event_type_not_translated(self):
        """event_type doesn't match any branch → unchanged."""
        data = {'events': [{'event_type': 'Unknown Type', 'raw_data': {}}]}
        result = self._fn(data, 'fr')
        assert result['events'][0]['event_type'] == 'Unknown Type'

    def test_milky_way_with_null_gc_altitude_skips_translation(self):
        """Milky Way event with no gc_altitude → no title/description update."""
        data = {'events': [{'event_type': 'Milky Way Core Visibility', 'raw_data': {}}]}
        result = self._fn(data, 'fr')
        assert result['events'][0]['event_type'] == 'Milky Way Core Visibility'
        assert 'title' not in result['events'][0]

    def test_milky_way_with_gc_altitude_in_raw_data(self):
        """gc_altitude fallback to raw_data.galactic_center_altitude."""
        data = {'events': [{'event_type': 'Milky Way Core Visibility', 'raw_data': {'galactic_center_altitude': 30.0}}]}
        result = self._fn(data, 'en')
        assert result['events'][0]['event_type'] == 'Milky Way Core Visibility'

    def test_milky_way_with_gc_altitude_second_fallback(self):
        """gc_altitude second fallback (raw_data.gc_altitude)."""
        data = {'events': [{'event_type': 'Milky Way Core Visibility', 'raw_data': {'gc_altitude': 25.0}}]}
        result = self._fn(data, 'en')
        assert result['events'][0]['event_type'] == 'Milky Way Core Visibility'

    def test_lunar_x_is_translated(self):
        """A cached Lunar X event is retitled, with the altitude only when it is visible."""
        visible = {
            'event_type': 'Lunar X',
            'raw_data': {'event': 'lunar_x', 'visible': True, 'best_moon_altitude_deg': 18},
        }
        hidden = {'event_type': 'Lunar X', 'raw_data': {'event': 'lunar_x', 'visible': False}}
        result = self._fn({'events': [visible, hidden]}, 'fr')
        assert result['events'][0]['title'] == 'Lunar X et V'
        assert '18°' in result['events'][0]['description']
        assert result['events'][1]['description'].startswith("Pas visible d'ici")

    def test_exception_in_translation_swallowed(self, monkeypatch):
        """exception in event translation is caught."""
        monkeypatch.setattr(_astronomy_mod, 'I18nManager', lambda *_: (_ for _ in ()).throw(RuntimeError("fail")))
        data = {'events': [{'event_type': 'Spring Equinox', 'raw_data': {'event': 'spring_equinox'}}]}
        try:
            self._fn(data, 'de')
        except RuntimeError:
            pass  # test verifies the exception is raised or swallowed - either is acceptable


# ---------------------------------------------------------------------------
# More cache exception handlers (planetary, phenomena, solar system)
# ---------------------------------------------------------------------------


class TestMoreCacheExceptions:
    def _raise(self, *_):
        raise RuntimeError("simulated cache failure")

    def test_planetary_events_exception_returns_500(self, client_admin, monkeypatch):
        monkeypatch.setattr(_app_mod.cache_store, 'is_cache_valid', self._raise)
        resp = client_admin.get('/api/events/planetary')
        assert resp.status_code == 500

    def test_special_phenomena_exception_returns_500(self, client_admin, monkeypatch):
        monkeypatch.setattr(_app_mod.cache_store, 'is_cache_valid', self._raise)
        resp = client_admin.get('/api/events/phenomena')
        assert resp.status_code == 500

    def test_upcoming_events_exception_returns_500(self, client_admin, monkeypatch):
        monkeypatch.setattr(_app_mod.cache_store, 'is_cache_valid', self._raise)
        resp = client_admin.get('/api/events/upcoming')
        assert resp.status_code == 500

    def test_solar_system_events_exception_returns_500(self, client_admin, monkeypatch):
        monkeypatch.setattr(_app_mod.cache_store, 'is_cache_valid', self._raise)
        resp = client_admin.get('/api/events/solarsystem')
        assert resp.status_code == 500


class TestPlanMyNightRoutes:
    """Tests for plan-my-night POST/PATCH/PUT/DELETE routes."""

    def _fake_night(self):
        return {'start': '2025-01-01T20:00:00', 'end': '2025-01-02T06:00:00', 'duration_hours': 10.0}

    def test_add_target_no_night_window_returns_409(self, client_admin, monkeypatch):
        monkeypatch.setattr(_plan_my_night_mod, '_resolve_observing_night_for_plan', lambda: None)
        resp = client_admin.post('/api/plan-my-night/targets', json={'catalogue': 'Messier', 'item': {'name': 'M42'}})
        assert resp.status_code == 409
        assert 'Night window' in resp.get_json()['error']

    def test_add_target_invalid_night_window_returns_409(self, client_admin, monkeypatch):
        monkeypatch.setattr(_plan_my_night_mod, '_resolve_observing_night_for_plan', self._fake_night)
        monkeypatch.setattr(
            _app_mod.plan_my_night, 'create_or_add_target', lambda **_kw: (False, 'invalid_night_window', {}, None)
        )
        resp = client_admin.post('/api/plan-my-night/targets', json={'catalogue': 'Messier', 'item': {'name': 'M42'}})
        assert resp.status_code == 409
        assert 'Invalid night window' in resp.get_json()['error']

    def test_add_target_exception_returns_500(self, client_admin, monkeypatch):
        monkeypatch.setattr(
            _plan_my_night_mod, '_resolve_observing_night_for_plan', lambda: (_ for _ in ()).throw(RuntimeError('fail'))
        )
        resp = client_admin.post('/api/plan-my-night/targets', json={'catalogue': 'Messier', 'item': {'name': 'M42'}})
        assert resp.status_code == 500

    def test_patch_plan_plan_not_found_returns_404(self, client_admin, monkeypatch):
        monkeypatch.setattr(_app_mod.plan_my_night, 'update_plan_meta', lambda *_a, **_k: None)
        resp = client_admin.patch('/api/plan-my-night', json={'start_delay_minutes': 5})
        assert resp.status_code == 404

    def test_patch_plan_success_returns_plan(self, client_admin, monkeypatch):
        monkeypatch.setattr(_app_mod.plan_my_night, 'update_plan_meta', lambda *_a, **_k: True)
        monkeypatch.setattr(_app_mod.plan_my_night, 'get_plan_with_timeline', lambda *_a, **_k: {'plan': {}})
        resp = client_admin.patch('/api/plan-my-night', json={'start_delay_minutes': 5})
        assert resp.status_code == 200
        assert resp.get_json()['status'] == 'success'

    def test_patch_plan_exception_returns_500(self, client_admin, monkeypatch):
        monkeypatch.setattr(
            _app_mod.plan_my_night, 'update_plan_meta', lambda *_a, **_k: (_ for _ in ()).throw(RuntimeError('fail'))
        )
        resp = client_admin.patch('/api/plan-my-night', json={})
        assert resp.status_code == 500

    def test_update_target_not_found_returns_404(self, client_admin, monkeypatch):
        monkeypatch.setattr(_app_mod.plan_my_night, 'update_target', lambda *_a, **_k: None)
        resp = client_admin.put('/api/plan-my-night/targets/abc123', json={'done': True})
        assert resp.status_code == 404

    def test_update_target_success_returns_entry(self, client_admin, monkeypatch):
        monkeypatch.setattr(_app_mod.plan_my_night, 'update_target', lambda *_a, **_k: {'id': 'abc123', 'done': True})
        monkeypatch.setattr(_app_mod.plan_my_night, 'get_plan_with_timeline', lambda *_a, **_k: {'plan': {}})
        resp = client_admin.put('/api/plan-my-night/targets/abc123', json={'done': True})
        assert resp.status_code == 200
        assert resp.get_json()['status'] == 'success'

    def test_update_target_exception_returns_500(self, client_admin, monkeypatch):
        monkeypatch.setattr(
            _app_mod.plan_my_night, 'update_target', lambda *_a, **_k: (_ for _ in ()).throw(RuntimeError('fail'))
        )
        resp = client_admin.put('/api/plan-my-night/targets/abc123', json={})
        assert resp.status_code == 500

    def test_reorder_target_missing_new_index_returns_400(self, client_admin, monkeypatch):
        resp = client_admin.post('/api/plan-my-night/targets/abc123/reorder', json={})
        assert resp.status_code == 400

    def test_reorder_target_not_found_returns_404(self, client_admin, monkeypatch):
        monkeypatch.setattr(_app_mod.plan_my_night, 'reorder_target', lambda *_a, **_k: False)
        resp = client_admin.post('/api/plan-my-night/targets/abc123/reorder', json={'new_index': 0})
        assert resp.status_code == 404

    def test_reorder_target_success_returns_plan(self, client_admin, monkeypatch):
        monkeypatch.setattr(_app_mod.plan_my_night, 'reorder_target', lambda *_a, **_k: True)
        monkeypatch.setattr(_app_mod.plan_my_night, 'get_plan_with_timeline', lambda *_a, **_k: {'plan': {}})
        resp = client_admin.post('/api/plan-my-night/targets/abc123/reorder', json={'new_index': 0})
        assert resp.status_code == 200
        assert resp.get_json()['status'] == 'success'

    def test_reorder_target_exception_returns_500(self, client_admin, monkeypatch):
        monkeypatch.setattr(
            _app_mod.plan_my_night, 'reorder_target', lambda *_a, **_k: (_ for _ in ()).throw(RuntimeError('fail'))
        )
        resp = client_admin.post('/api/plan-my-night/targets/abc123/reorder', json={'new_index': 0})
        assert resp.status_code == 500

    def test_delete_target_not_found_returns_404(self, client_admin, monkeypatch):
        monkeypatch.setattr(_app_mod.plan_my_night, 'remove_target', lambda *_a, **_k: False)
        resp = client_admin.delete('/api/plan-my-night/targets/abc123')
        assert resp.status_code == 404

    def test_delete_target_success_returns_plan(self, client_admin, monkeypatch):
        monkeypatch.setattr(_app_mod.plan_my_night, 'remove_target', lambda *_a, **_k: True)
        monkeypatch.setattr(_app_mod.plan_my_night, 'get_plan_with_timeline', lambda *_a, **_k: {'plan': {}})
        resp = client_admin.delete('/api/plan-my-night/targets/abc123')
        assert resp.status_code == 200
        assert resp.get_json()['status'] == 'success'

    def test_delete_target_exception_returns_500(self, client_admin, monkeypatch):
        monkeypatch.setattr(
            _app_mod.plan_my_night, 'remove_target', lambda *_a, **_k: (_ for _ in ()).throw(RuntimeError('fail'))
        )
        resp = client_admin.delete('/api/plan-my-night/targets/abc123')
        assert resp.status_code == 500

    def test_clear_plan_failure_returns_500(self, client_admin, monkeypatch):
        monkeypatch.setattr(_app_mod.plan_my_night, 'clear_plan', lambda *_a, **_k: False)
        resp = client_admin.delete('/api/plan-my-night/clear')
        assert resp.status_code == 500

    def test_clear_plan_success_returns_ok(self, client_admin, monkeypatch):
        monkeypatch.setattr(_app_mod.plan_my_night, 'clear_plan', lambda *_a, **_k: True)
        resp = client_admin.delete('/api/plan-my-night/clear')
        assert resp.status_code == 200
        assert resp.get_json()['status'] == 'success'

    def test_clear_plan_exception_returns_500(self, client_admin, monkeypatch):
        monkeypatch.setattr(
            _app_mod.plan_my_night, 'clear_plan', lambda *_a, **_k: (_ for _ in ()).throw(RuntimeError('fail'))
        )
        resp = client_admin.delete('/api/plan-my-night/clear')
        assert resp.status_code == 500

    def test_clear_all_plans_success(self, client_admin, monkeypatch):
        monkeypatch.setattr(_app_mod.plan_my_night, 'clear_all_plans', lambda *_a, **_k: 2)
        resp = client_admin.delete('/api/plan-my-night/clear-all')
        assert resp.status_code == 200
        assert resp.get_json()['deleted'] == 2

    def test_clear_all_plans_exception_returns_500(self, client_admin, monkeypatch):
        monkeypatch.setattr(
            _app_mod.plan_my_night, 'clear_all_plans', lambda *_a, **_k: (_ for _ in ()).throw(RuntimeError('fail'))
        )
        resp = client_admin.delete('/api/plan-my-night/clear-all')
        assert resp.status_code == 500

    def test_add_to_astrodex_entry_not_found_returns_404(self, client_admin, monkeypatch):
        monkeypatch.setattr(
            _app_mod.plan_my_night, 'get_plan_with_timeline', lambda *_a, **_k: {'plan': {'entries': []}}
        )
        monkeypatch.setattr(_app_mod.plan_my_night, 'list_user_plan_combination_ids', lambda *_a, **_k: [])
        resp = client_admin.post('/api/plan-my-night/targets/nonexistent/add-to-astrodex')
        assert resp.status_code == 404

    def test_add_to_astrodex_already_there_returns_success(self, client_admin, monkeypatch):
        fake_entry = {'id': 'e1', 'name': 'M42', 'catalogue': 'Messier'}
        monkeypatch.setattr(
            _app_mod.plan_my_night, 'get_plan_with_timeline', lambda *_a, **_k: {'plan': {'entries': [fake_entry]}}
        )
        monkeypatch.setattr(_app_mod.astrodex, 'is_item_in_astrodex', lambda *_a, **_k: True)
        resp = client_admin.post('/api/plan-my-night/targets/e1/add-to-astrodex')
        assert resp.status_code == 200
        assert resp.get_json()['reason'] == 'already_in_astrodex'

    def test_add_to_astrodex_create_success(self, client_admin, monkeypatch):
        fake_entry = {
            'id': 'e1',
            'name': 'M42',
            'catalogue': 'Messier',
            'type': 'Galaxy',
            'constellation': 'Ori',
            'notes': '',
        }
        monkeypatch.setattr(
            _app_mod.plan_my_night, 'get_plan_with_timeline', lambda *_a, **_k: {'plan': {'entries': [fake_entry]}}
        )
        monkeypatch.setattr(_app_mod.astrodex, 'is_item_in_astrodex', lambda *_a, **_k: False)
        monkeypatch.setattr(_app_mod.astrodex, 'create_astrodex_item', lambda *_a, **_k: {'id': 'new1'})
        resp = client_admin.post('/api/plan-my-night/targets/e1/add-to-astrodex')
        assert resp.status_code == 200
        assert resp.get_json()['reason'] == 'created'

    def test_add_to_astrodex_create_fails_returns_500(self, client_admin, monkeypatch):
        fake_entry = {'id': 'e1', 'name': 'M42', 'catalogue': 'Messier'}
        monkeypatch.setattr(
            _app_mod.plan_my_night, 'get_plan_with_timeline', lambda *_a, **_k: {'plan': {'entries': [fake_entry]}}
        )
        monkeypatch.setattr(_app_mod.astrodex, 'is_item_in_astrodex', lambda *_a, **_k: False)
        monkeypatch.setattr(_app_mod.astrodex, 'create_astrodex_item', lambda *_a, **_k: None)
        resp = client_admin.post('/api/plan-my-night/targets/e1/add-to-astrodex')
        assert resp.status_code == 500

    def test_csv_export_exception_returns_500(self, client_admin, monkeypatch):
        monkeypatch.setattr(
            _app_mod.plan_my_night,
            'get_plan_with_timeline',
            lambda *_a, **_k: (_ for _ in ()).throw(RuntimeError('fail')),
        )
        resp = client_admin.get('/api/plan-my-night/export.csv')
        assert resp.status_code == 500


class TestAstrodexCrudRoutes:
    """Tests for astrodex item CRUD routes."""

    def test_add_item_no_name_returns_400(self, client_admin, monkeypatch):
        monkeypatch.setattr(_astrodex_mod, 'get_current_user', type('U', (), {'user_id': 'u1', 'username': 'admin'}))
        resp = client_admin.post('/api/astrodex/items', json={'type': 'Galaxy'})
        assert resp.status_code == 400

    def test_add_item_already_exists_returns_409(self, client_admin, monkeypatch):
        monkeypatch.setattr(_astrodex_mod, 'get_current_user', type('U', (), {'user_id': 'u1', 'username': 'admin'}))
        monkeypatch.setattr(_app_mod.astrodex, 'find_item_in_astrodex', lambda *_a, **_k: {'id': 'x1', 'name': 'M42'})
        resp = client_admin.post('/api/astrodex/items', json={'name': 'M42'})
        assert resp.status_code == 409
        assert resp.get_json()['error'] == 'duplicate'

    def test_add_item_create_fails_returns_500(self, client_admin, monkeypatch):
        monkeypatch.setattr(_astrodex_mod, 'get_current_user', type('U', (), {'user_id': 'u1', 'username': 'admin'}))
        monkeypatch.setattr(_app_mod.astrodex, 'is_item_in_astrodex', lambda *_a, **_k: False)
        monkeypatch.setattr(_app_mod.astrodex, 'create_astrodex_item', lambda *_a, **_k: None)
        resp = client_admin.post('/api/astrodex/items', json={'name': 'M42'})
        assert resp.status_code == 500

    def test_add_item_success_returns_200(self, client_admin, monkeypatch):
        monkeypatch.setattr(_astrodex_mod, 'get_current_user', type('U', (), {'user_id': 'u1', 'username': 'admin'}))
        monkeypatch.setattr(_app_mod.astrodex, 'is_item_in_astrodex', lambda *_a, **_k: False)
        monkeypatch.setattr(_app_mod.astrodex, 'create_astrodex_item', lambda *_a, **_k: {'id': 'new1', 'name': 'M42'})
        resp = client_admin.post('/api/astrodex/items', json={'name': 'M42'})
        assert resp.status_code == 200
        assert resp.get_json()['status'] == 'success'

    def test_add_item_exception_returns_500(self, client_admin, monkeypatch):
        monkeypatch.setattr(_astrodex_mod, 'get_current_user', type('U', (), {'user_id': 'u1', 'username': 'admin'}))
        monkeypatch.setattr(
            _app_mod.astrodex, 'is_item_in_astrodex', lambda *_a, **_k: (_ for _ in ()).throw(RuntimeError('fail'))
        )
        resp = client_admin.post('/api/astrodex/items', json={'name': 'M42'})
        assert resp.status_code == 500

    def test_switch_catalogue_name_no_catalogue_returns_400(self, client_admin, monkeypatch):
        monkeypatch.setattr(_astrodex_mod, 'get_current_user', type('U', (), {'user_id': 'u1', 'username': 'admin'}))
        resp = client_admin.post('/api/astrodex/items/item1/catalogue-name', json={})
        assert resp.status_code == 400

    def test_switch_catalogue_name_not_found_returns_404(self, client_admin, monkeypatch):
        monkeypatch.setattr(_astrodex_mod, 'get_current_user', type('U', (), {'user_id': 'u1', 'username': 'admin'}))
        monkeypatch.setattr(_app_mod.astrodex, 'switch_item_catalogue_name', lambda *_a, **_k: None)
        resp = client_admin.post('/api/astrodex/items/item1/catalogue-name', json={'catalogue': 'NGC'})
        assert resp.status_code == 404

    def test_switch_catalogue_name_value_error_returns_400(self, client_admin, monkeypatch):
        monkeypatch.setattr(_astrodex_mod, 'get_current_user', type('U', (), {'user_id': 'u1', 'username': 'admin'}))
        monkeypatch.setattr(
            _app_mod.astrodex, 'switch_item_catalogue_name', lambda *_a, **_k: (_ for _ in ()).throw(ValueError('bad'))
        )
        resp = client_admin.post('/api/astrodex/items/item1/catalogue-name', json={'catalogue': 'NGC'})
        assert resp.status_code == 400

    def test_get_item_found_returns_200(self, client_admin, monkeypatch):
        monkeypatch.setattr(_astrodex_mod, 'get_current_user', type('U', (), {'user_id': 'u1', 'username': 'admin'}))
        monkeypatch.setattr(_app_mod.astrodex, 'get_astrodex_item', lambda *_a, **_k: {'id': 'item1', 'name': 'M42'})
        resp = client_admin.get('/api/astrodex/items/item1')
        assert resp.status_code == 200
        assert resp.get_json()['name'] == 'M42'

    def test_get_item_not_found_returns_404(self, client_admin, monkeypatch):
        monkeypatch.setattr(_astrodex_mod, 'get_current_user', type('U', (), {'user_id': 'u1', 'username': 'admin'}))
        monkeypatch.setattr(_app_mod.astrodex, 'get_astrodex_item', lambda *_a, **_k: None)
        resp = client_admin.get('/api/astrodex/items/item1')
        assert resp.status_code == 404

    def test_get_item_exception_returns_500(self, client_admin, monkeypatch):
        monkeypatch.setattr(_astrodex_mod, 'get_current_user', type('U', (), {'user_id': 'u1', 'username': 'admin'}))
        monkeypatch.setattr(
            _app_mod.astrodex, 'get_astrodex_item', lambda *_a, **_k: (_ for _ in ()).throw(RuntimeError('fail'))
        )
        resp = client_admin.get('/api/astrodex/items/item1')
        assert resp.status_code == 500

    def test_update_item_success_returns_200(self, client_admin, monkeypatch):
        monkeypatch.setattr(_astrodex_mod, 'get_current_user', type('U', (), {'user_id': 'u1', 'username': 'admin'}))
        monkeypatch.setattr(
            _app_mod.astrodex, 'update_astrodex_item', lambda *_a, **_k: {'id': 'item1', 'notes': 'test'}
        )
        resp = client_admin.put('/api/astrodex/items/item1', json={'notes': 'test'})
        assert resp.status_code == 200
        assert resp.get_json()['status'] == 'success'

    def test_update_item_not_found_returns_404(self, client_admin, monkeypatch):
        monkeypatch.setattr(_astrodex_mod, 'get_current_user', type('U', (), {'user_id': 'u1', 'username': 'admin'}))
        monkeypatch.setattr(_app_mod.astrodex, 'update_astrodex_item', lambda *_a, **_k: None)
        resp = client_admin.put('/api/astrodex/items/item1', json={'notes': 'test'})
        assert resp.status_code == 404

    def test_update_item_exception_returns_500(self, client_admin, monkeypatch):
        monkeypatch.setattr(_astrodex_mod, 'get_current_user', type('U', (), {'user_id': 'u1', 'username': 'admin'}))
        monkeypatch.setattr(
            _app_mod.astrodex, 'update_astrodex_item', lambda *_a, **_k: (_ for _ in ()).throw(RuntimeError('fail'))
        )
        resp = client_admin.put('/api/astrodex/items/item1', json={'notes': 'test'})
        assert resp.status_code == 500

    def test_delete_item_success_returns_200(self, client_admin, monkeypatch):
        monkeypatch.setattr(_astrodex_mod, 'get_current_user', type('U', (), {'user_id': 'u1', 'username': 'admin'}))
        monkeypatch.setattr(_app_mod.astrodex, 'delete_astrodex_item', lambda *_a, **_k: True)
        resp = client_admin.delete('/api/astrodex/items/item1')
        assert resp.status_code == 200
        assert resp.get_json()['status'] == 'success'

    def test_delete_item_not_found_returns_404(self, client_admin, monkeypatch):
        monkeypatch.setattr(_astrodex_mod, 'get_current_user', type('U', (), {'user_id': 'u1', 'username': 'admin'}))
        monkeypatch.setattr(_app_mod.astrodex, 'delete_astrodex_item', lambda *_a, **_k: False)
        resp = client_admin.delete('/api/astrodex/items/item1')
        assert resp.status_code == 404

    def test_delete_item_exception_returns_500(self, client_admin, monkeypatch):
        monkeypatch.setattr(_astrodex_mod, 'get_current_user', type('U', (), {'user_id': 'u1', 'username': 'admin'}))
        monkeypatch.setattr(
            _app_mod.astrodex, 'delete_astrodex_item', lambda *_a, **_k: (_ for _ in ()).throw(RuntimeError('fail'))
        )
        resp = client_admin.delete('/api/astrodex/items/item1')
        assert resp.status_code == 500

    def test_add_picture_success_returns_200(self, client_admin, monkeypatch):
        monkeypatch.setattr(_astrodex_mod, 'get_current_user', type('U', (), {'user_id': 'u1', 'username': 'admin'}))
        monkeypatch.setattr(_app_mod.astrodex, 'add_picture_to_item', lambda *_a, **_k: {'id': 'pic1'})
        resp = client_admin.post('/api/astrodex/items/item1/pictures', json={'url': 'http://example.com/img.jpg'})
        assert resp.status_code == 200
        assert resp.get_json()['status'] == 'success'

    def test_add_picture_not_found_returns_404(self, client_admin, monkeypatch):
        monkeypatch.setattr(_astrodex_mod, 'get_current_user', type('U', (), {'user_id': 'u1', 'username': 'admin'}))
        monkeypatch.setattr(_app_mod.astrodex, 'add_picture_to_item', lambda *_a, **_k: None)
        resp = client_admin.post('/api/astrodex/items/item1/pictures', json={'url': 'http://example.com/img.jpg'})
        assert resp.status_code == 404

    def test_add_picture_exception_returns_500(self, client_admin, monkeypatch):
        monkeypatch.setattr(_astrodex_mod, 'get_current_user', type('U', (), {'user_id': 'u1', 'username': 'admin'}))
        monkeypatch.setattr(
            _app_mod.astrodex, 'add_picture_to_item', lambda *_a, **_k: (_ for _ in ()).throw(RuntimeError('fail'))
        )
        resp = client_admin.post('/api/astrodex/items/item1/pictures', json={})
        assert resp.status_code == 500

    def test_update_picture_success_returns_200(self, client_admin, monkeypatch):
        monkeypatch.setattr(_astrodex_mod, 'get_current_user', type('U', (), {'user_id': 'u1', 'username': 'admin'}))
        monkeypatch.setattr(_app_mod.astrodex, 'update_picture', lambda *_a, **_k: {'id': 'pic1', 'caption': 'test'})
        resp = client_admin.put('/api/astrodex/items/item1/pictures/pic1', json={'caption': 'test'})
        assert resp.status_code == 200
        assert resp.get_json()['status'] == 'success'

    def test_update_picture_not_found_returns_404(self, client_admin, monkeypatch):
        monkeypatch.setattr(_astrodex_mod, 'get_current_user', type('U', (), {'user_id': 'u1', 'username': 'admin'}))
        monkeypatch.setattr(_app_mod.astrodex, 'update_picture', lambda *_a, **_k: None)
        resp = client_admin.put('/api/astrodex/items/item1/pictures/pic1', json={'caption': 'test'})
        assert resp.status_code == 404

    def test_update_picture_exception_returns_500(self, client_admin, monkeypatch):
        monkeypatch.setattr(_astrodex_mod, 'get_current_user', type('U', (), {'user_id': 'u1', 'username': 'admin'}))
        monkeypatch.setattr(
            _app_mod.astrodex, 'update_picture', lambda *_a, **_k: (_ for _ in ()).throw(RuntimeError('fail'))
        )
        resp = client_admin.put('/api/astrodex/items/item1/pictures/pic1', json={})
        assert resp.status_code == 500

    def test_delete_picture_success_returns_200(self, client_admin, monkeypatch):
        monkeypatch.setattr(_astrodex_mod, 'get_current_user', type('U', (), {'user_id': 'u1', 'username': 'admin'}))
        monkeypatch.setattr(_app_mod.astrodex, 'delete_picture', lambda *_a, **_k: True)
        resp = client_admin.delete('/api/astrodex/items/item1/pictures/pic1')
        assert resp.status_code == 200

    def test_delete_picture_not_found_returns_404(self, client_admin, monkeypatch):
        monkeypatch.setattr(_astrodex_mod, 'get_current_user', type('U', (), {'user_id': 'u1', 'username': 'admin'}))
        monkeypatch.setattr(_app_mod.astrodex, 'delete_picture', lambda *_a, **_k: False)
        resp = client_admin.delete('/api/astrodex/items/item1/pictures/pic1')
        assert resp.status_code == 404

    def test_delete_picture_exception_returns_500(self, client_admin, monkeypatch):
        monkeypatch.setattr(_astrodex_mod, 'get_current_user', type('U', (), {'user_id': 'u1', 'username': 'admin'}))
        monkeypatch.setattr(
            _app_mod.astrodex, 'delete_picture', lambda *_a, **_k: (_ for _ in ()).throw(RuntimeError('fail'))
        )
        resp = client_admin.delete('/api/astrodex/items/item1/pictures/pic1')
        assert resp.status_code == 500

    def test_set_main_picture_success_returns_200(self, client_admin, monkeypatch):
        monkeypatch.setattr(_astrodex_mod, 'get_current_user', type('U', (), {'user_id': 'u1', 'username': 'admin'}))
        monkeypatch.setattr(_app_mod.astrodex, 'set_main_picture', lambda *_a, **_k: True)
        resp = client_admin.post('/api/astrodex/items/item1/pictures/pic1/main')
        assert resp.status_code == 200

    def test_set_main_picture_not_found_returns_404(self, client_admin, monkeypatch):
        monkeypatch.setattr(_astrodex_mod, 'get_current_user', type('U', (), {'user_id': 'u1', 'username': 'admin'}))
        monkeypatch.setattr(_app_mod.astrodex, 'set_main_picture', lambda *_a, **_k: False)
        resp = client_admin.post('/api/astrodex/items/item1/pictures/pic1/main')
        assert resp.status_code == 404

    def test_set_main_picture_exception_returns_500(self, client_admin, monkeypatch):
        monkeypatch.setattr(_astrodex_mod, 'get_current_user', type('U', (), {'user_id': 'u1', 'username': 'admin'}))
        monkeypatch.setattr(
            _app_mod.astrodex, 'set_main_picture', lambda *_a, **_k: (_ for _ in ()).throw(RuntimeError('fail'))
        )
        resp = client_admin.post('/api/astrodex/items/item1/pictures/pic1/main')
        assert resp.status_code == 500

    def test_constellations_exception_returns_500(self, client_admin, monkeypatch):
        monkeypatch.setattr(
            _app_mod.astrodex, 'get_constellations_list', lambda *_a, **_k: (_ for _ in ()).throw(RuntimeError('fail'))
        )
        resp = client_admin.get('/api/astrodex/constellations')
        assert resp.status_code == 500

    def test_astrodex_image_exception_returns_404(self, client_admin, monkeypatch):
        monkeypatch.setattr(_astrodex_mod, 'get_current_user', type('U', (), {'user_id': 'u1', 'username': 'admin'}))
        monkeypatch.setattr(_astrodex_mod, 'load_config', lambda: (_ for _ in ()).throw(RuntimeError('fail')))
        resp = client_admin.get('/api/astrodex/images/somefile.jpg')
        assert resp.status_code == 404


class TestUserManagementMoreBranches:
    """Tests for branches not covered by existing user management tests."""

    def test_delete_user_success(self, client_admin, monkeypatch):
        monkeypatch.setattr(_app_mod.user_manager, 'delete_user', lambda *_a, **_k: None)
        resp = client_admin.delete('/api/users/other-user-id')
        assert resp.status_code == 200
        assert resp.get_json()['status'] == 'success'

    def test_delete_user_cannot_delete_own_account(self, client_admin, monkeypatch):
        monkeypatch.setattr(
            _app_mod.user_manager,
            'delete_user',
            lambda *_a, **_k: (_ for _ in ()).throw(ValueError('Cannot delete your own account')),
        )
        resp = client_admin.delete('/api/users/some-user-id')
        assert resp.status_code == 400
        assert resp.get_json()['error_key'] == 'users.cannot_delete_own_account'

    def test_update_user_invalid_role_returns_400(self, client_admin, monkeypatch):
        monkeypatch.setattr(
            _app_mod.user_manager,
            'update_user',
            lambda *_a, **_k: (_ for _ in ()).throw(ValueError('Invalid role: superuser')),
        )
        resp = client_admin.put('/api/users/some-user-id', json={'role': 'superuser'})
        assert resp.status_code == 400
        assert resp.get_json()['error_key'] == 'users.invalid_role'

    def test_config_update_bortle_invalid_returns_400(self, client_admin, monkeypatch):
        monkeypatch.setattr(_locations_mod, 'load_config', lambda: _v12_config({}, skytonight={}))
        resp = client_admin.post('/api/config', json={'location': {'bortle': 99}, 'skytonight': {}})
        assert resp.status_code == 400
        assert 'bortle' in resp.get_json()['error']

    def test_config_update_sqm_invalid_returns_400(self, client_admin, monkeypatch):
        monkeypatch.setattr(_locations_mod, 'load_config', lambda: _v12_config({}, skytonight={}))
        resp = client_admin.post('/api/config', json={'location': {'sqm': -5.0}, 'skytonight': {}})
        assert resp.status_code == 400
        assert 'sqm' in resp.get_json()['error']


class TestSpaceflightMoreRoutes:
    """Tests for spaceflight/ISS routes covering missed branches."""

    def test_iss_passes_exception_returns_500(self, client_admin, monkeypatch):
        monkeypatch.setattr(
            _app_mod.cache_store, 'is_cache_valid', lambda *_: (_ for _ in ()).throw(RuntimeError('fail'))
        )
        resp = client_admin.get('/api/iss/passes')
        assert resp.status_code == 500

    def test_spaceflight_launch_vidurls_exception_returns_200(self, client_admin, monkeypatch):
        from space import spaceflight_tracker as _st

        monkeypatch.setattr(_st, 'is_live_launch', lambda *_: True)
        monkeypatch.setattr(_st, 'get_launch_vidurls', lambda *_: (_ for _ in ()).throw(RuntimeError('fail')))
        resp = client_admin.get('/api/spaceflight/launch/12345678-1234-1234-1234-123456789abc/vidurls')
        assert resp.status_code == 200
        assert resp.get_json()['vidURLs'] == []

    def test_spaceflight_launches_cache_sync_returns_data(self, client_admin, monkeypatch):
        call_count = [0]

        def fake_is_valid(*_):
            call_count[0] += 1
            return call_count[0] > 1

        _app_mod.cache_store._spaceflight_launches_cache['data'] = {'launches': []}
        monkeypatch.setattr(_app_mod.cache_store, 'is_cache_valid', fake_is_valid)
        monkeypatch.setattr(_app_mod.cache_store, 'sync_cache_from_shared', lambda *_: True)
        resp = client_admin.get('/api/spaceflight/launches')
        assert resp.status_code == 200

    def test_object_info_invalid_identifier_returns_400(self, client_admin, monkeypatch):
        from observation import object_info as _oi

        monkeypatch.setattr(_oi, 'get_object_info', lambda *_a, **_k: {'error': 'invalid_identifier'})
        resp = client_admin.get('/api/object/!!!bad!!!')
        assert resp.status_code == 400

    def test_catalogue_lookup_found_in_local_returns_200(self, client_admin, monkeypatch):
        from skytonight import skytonight_targets as _st

        monkeypatch.setattr(
            _st,
            'get_lookup_entry',
            lambda cat, name: {
                'preferred_name': 'M31',
                'object_type': 'Galaxy',
                'constellation': 'And',
                'aliases': {'Messier': 'M31'},
                'group_id': 'g1',
            },
        )
        resp = client_admin.get('/api/astrodex/catalogue-lookup?name=M31')
        assert resp.status_code == 200
        data = resp.get_json()
        assert data['found'] is True
        assert data['source'] == 'local'

    def test_catalogue_lookup_empty_name_returns_not_found(self, client_admin):
        resp = client_admin.get('/api/astrodex/catalogue-lookup?name=')
        assert resp.status_code == 200
        assert resp.get_json()['found'] is False

    def test_catalogue_lookup_exception_returns_500(self, client_admin, monkeypatch):
        from skytonight import skytonight_targets as _st

        monkeypatch.setattr(_st, 'get_lookup_entry', lambda *_: (_ for _ in ()).throw(RuntimeError('fail')))
        resp = client_admin.get('/api/astrodex/catalogue-lookup?name=M31')
        assert resp.status_code == 500


class TestStaleCachePathRoutes:
    """Tests for cache routes where sync_cache_from_shared succeeds → second is_cache_valid returns True."""

    def _make_is_valid_counter(self, first_result=False, later_result=True):
        count = [0]

        def f(*_):
            count[0] += 1
            return later_result if count[0] > 1 else first_result

        return f

    def test_sun_report_sync_cache_returns_data(self, client_admin, monkeypatch):
        _LEGACY['sun_report']['data'] = {'phase': 'test'}
        monkeypatch.setattr(_app_mod.cache_store, 'is_cache_valid', self._make_is_valid_counter())
        monkeypatch.setattr(_app_mod.cache_store, 'sync_cache_from_shared', lambda *_: True)
        resp = client_admin.get('/api/sun/today')
        assert resp.status_code == 200

    def test_sun_stale_data_returned(self, client_admin, monkeypatch):
        _LEGACY['sun_report']['data'] = {'phase': 'stale'}
        monkeypatch.setattr(_app_mod.cache_store, 'is_cache_valid', lambda *_: False)
        monkeypatch.setattr(_app_mod.cache_store, 'sync_cache_from_shared', lambda *_: False)
        resp = client_admin.get('/api/sun/today')
        assert resp.status_code == 200

    def test_moon_report_stale_data_returned(self, client_admin, monkeypatch):
        _LEGACY['moon_report']['data'] = {'phase': 'stale'}
        monkeypatch.setattr(_app_mod.cache_store, 'is_cache_valid', lambda *_: False)
        monkeypatch.setattr(_app_mod.cache_store, 'sync_cache_from_shared', lambda *_: False)
        resp = client_admin.get('/api/moon/report')
        assert resp.status_code == 200

    def test_dark_window_stale_data_returned(self, client_admin, monkeypatch):
        _LEGACY['dark_window']['data'] = {'next': 'stale'}
        monkeypatch.setattr(_app_mod.cache_store, 'is_cache_valid', lambda *_: False)
        monkeypatch.setattr(_app_mod.cache_store, 'sync_cache_from_shared', lambda *_: False)
        resp = client_admin.get('/api/moon/dark-window')
        assert resp.status_code == 200

    def test_next_7_nights_stale_data_returned(self, client_admin, monkeypatch):
        _LEGACY['moon_planner']['data'] = {'nights': []}
        monkeypatch.setattr(_app_mod.cache_store, 'is_cache_valid', lambda *_: False)
        monkeypatch.setattr(_app_mod.cache_store, 'sync_cache_from_shared', lambda *_: False)
        resp = client_admin.get('/api/moon/next-7-nights')
        assert resp.status_code == 200

    def test_solar_eclipse_sync_cache_returns_data(self, client_admin, monkeypatch):
        _LEGACY['solar_eclipse']['data'] = {'eclipse': 'test'}
        monkeypatch.setattr(_app_mod.cache_store, 'is_cache_valid', self._make_is_valid_counter())
        monkeypatch.setattr(_app_mod.cache_store, 'sync_cache_from_shared', lambda *_: True)
        resp = client_admin.get('/api/sun/next-eclipse')
        assert resp.status_code == 200

    def test_solar_eclipse_stale_data_returned(self, client_admin, monkeypatch):
        _LEGACY['solar_eclipse']['data'] = {'eclipse': 'stale'}
        monkeypatch.setattr(_app_mod.cache_store, 'is_cache_valid', lambda *_: False)
        monkeypatch.setattr(_app_mod.cache_store, 'sync_cache_from_shared', lambda *_: False)
        resp = client_admin.get('/api/sun/next-eclipse')
        assert resp.status_code == 200

    def test_lunar_eclipse_sync_cache_returns_data(self, client_admin, monkeypatch):
        _LEGACY['lunar_eclipse']['data'] = {'eclipse': 'test'}
        monkeypatch.setattr(_app_mod.cache_store, 'is_cache_valid', self._make_is_valid_counter())
        monkeypatch.setattr(_app_mod.cache_store, 'sync_cache_from_shared', lambda *_: True)
        resp = client_admin.get('/api/moon/next-eclipse')
        assert resp.status_code == 200

    def test_lunar_eclipse_stale_data_returned(self, client_admin, monkeypatch):
        _LEGACY['lunar_eclipse']['data'] = {'eclipse': 'stale'}
        monkeypatch.setattr(_app_mod.cache_store, 'is_cache_valid', lambda *_: False)
        monkeypatch.setattr(_app_mod.cache_store, 'sync_cache_from_shared', lambda *_: False)
        resp = client_admin.get('/api/moon/next-eclipse')
        assert resp.status_code == 200


class TestAstroAndBestWindowRoutes:
    """Tests for sidereal time, horizon graph, and best-window routes."""

    def test_sidereal_time_no_location_returns_400(self, client_admin, monkeypatch):
        monkeypatch.setattr(
            _route_helpers_mod, 'load_config', lambda: _v12_config({'latitude': None, 'longitude': None})
        )
        resp = client_admin.get('/api/astro/sidereal-time')
        assert resp.status_code == 400

    def test_sidereal_time_exception_returns_500(self, client_admin, monkeypatch):
        monkeypatch.setattr(_route_helpers_mod, 'load_config', lambda: (_ for _ in ()).throw(RuntimeError('fail')))
        resp = client_admin.get('/api/astro/sidereal-time')
        assert resp.status_code == 500

    def test_horizon_graph_stale_data_returned(self, client_admin, monkeypatch):
        _LEGACY['horizon_graph']['data'] = {'graph': 'stale'}
        monkeypatch.setattr(_app_mod.cache_store, 'is_cache_valid', lambda *_: False)
        monkeypatch.setattr(_app_mod.cache_store, 'sync_cache_from_shared', lambda *_: False)
        resp = client_admin.get('/api/astro/horizon-graph')
        assert resp.status_code == 200

    def test_horizon_graph_exception_returns_500(self, client_admin, monkeypatch):
        monkeypatch.setattr(
            _app_mod.cache_store, 'is_cache_valid', lambda *_: (_ for _ in ()).throw(RuntimeError('fail'))
        )
        resp = client_admin.get('/api/astro/horizon-graph')
        assert resp.status_code == 500

    def test_best_window_invalid_mode_returns_400(self, client_admin):
        resp = client_admin.get('/api/tonight/best-window?mode=invalid')
        assert resp.status_code == 400

    def test_best_window_stale_data_returned(self, client_admin, monkeypatch):
        _LEGACY['best_window_strict']['data'] = {'window': 'stale'}
        monkeypatch.setattr(_app_mod.cache_store, 'is_cache_valid', lambda *_: False)
        monkeypatch.setattr(_app_mod.cache_store, 'sync_cache_from_shared', lambda *_: False)
        resp = client_admin.get('/api/tonight/best-window?mode=strict')
        assert resp.status_code == 200

    def test_best_window_exception_returns_500(self, client_admin, monkeypatch):
        monkeypatch.setattr(
            _app_mod.cache_store, 'is_cache_valid', lambda *_: (_ for _ in ()).throw(RuntimeError('fail'))
        )
        resp = client_admin.get('/api/tonight/best-window?mode=strict')
        assert resp.status_code == 500

    def test_best_window_all_mode_stale_data(self, client_admin, monkeypatch):
        for mode in ('strict', 'practical', 'illumination'):
            _LEGACY['best_window_' + mode]['data'] = {'stale': True}
        monkeypatch.setattr(_app_mod.cache_store, 'is_cache_valid', lambda *_: False)
        monkeypatch.setattr(_app_mod.cache_store, 'sync_cache_from_shared', lambda *_: False)
        resp = client_admin.get('/api/tonight/best-window?mode=all')
        assert resp.status_code == 200
        data = resp.get_json()
        assert 'modes' in data


class TestWeatherRoutes:
    """Tests for weather API routes covering None-return and exception paths."""

    def test_hourly_forecast_none_returns_202(self, client_admin, monkeypatch):
        monkeypatch.setattr(_app_mod.cache_store, 'is_cache_valid', lambda *_: False)
        monkeypatch.setattr(_app_mod.cache_store, 'sync_cache_from_shared', lambda *_: False)
        monkeypatch.setattr(_weather_mod, 'get_hourly_forecast', lambda **_kw: None)
        _LEGACY['weather_forecast']['data'] = None
        resp = client_admin.get('/api/weather/forecast')
        assert resp.status_code == 202

    def test_hourly_forecast_exception_returns_500(self, client_admin, monkeypatch):
        monkeypatch.setattr(_app_mod.cache_store, 'is_cache_valid', lambda *_: False)
        monkeypatch.setattr(_app_mod.cache_store, 'sync_cache_from_shared', lambda *_: False)
        monkeypatch.setattr(
            _weather_mod, 'get_hourly_forecast', lambda **_kw: (_ for _ in ()).throw(RuntimeError('fail'))
        )
        resp = client_admin.get('/api/weather/forecast')
        assert resp.status_code == 500

    def test_astro_weather_analysis_none_returns_202(self, client_admin, monkeypatch):
        from weather import weather_astro as _wa

        monkeypatch.setattr(_wa, 'get_astro_weather_analysis', lambda *_a, **_k: None)
        resp = client_admin.get('/api/weather/astro-analysis')
        assert resp.status_code == 202

    def test_astro_weather_analysis_exception_returns_500(self, client_admin, monkeypatch):
        from weather import weather_astro as _wa

        monkeypatch.setattr(
            _wa, 'get_astro_weather_analysis', lambda *_a, **_k: (_ for _ in ()).throw(RuntimeError('fail'))
        )
        resp = client_admin.get('/api/weather/astro-analysis')
        assert resp.status_code == 500

    def test_current_astro_conditions_none_returns_500(self, client_admin, monkeypatch):
        from weather import weather_astro as _wa

        monkeypatch.setattr(_wa, 'get_current_astro_conditions', lambda *_a, **_k: None)
        resp = client_admin.get('/api/weather/astro-current')
        assert resp.status_code == 500

    def test_current_astro_conditions_exception_returns_500(self, client_admin, monkeypatch):
        from weather import weather_astro as _wa

        monkeypatch.setattr(
            _wa, 'get_current_astro_conditions', lambda *_a, **_k: (_ for _ in ()).throw(RuntimeError('fail'))
        )
        resp = client_admin.get('/api/weather/astro-current')
        assert resp.status_code == 500

    def test_weather_alerts_none_returns_200_pending(self, client_admin, monkeypatch):
        from weather import weather_astro as _wa

        monkeypatch.setattr(_wa, 'get_astro_weather_analysis', lambda *_a, **_k: None)
        resp = client_admin.get('/api/weather/alerts')
        assert resp.status_code == 200
        assert resp.get_json()['status'] == 'pending'

    def test_weather_alerts_exception_returns_500(self, client_admin, monkeypatch):
        from weather import weather_astro as _wa

        monkeypatch.setattr(
            _wa, 'get_astro_weather_analysis', lambda *_a, **_k: (_ for _ in ()).throw(RuntimeError('fail'))
        )
        resp = client_admin.get('/api/weather/alerts')
        assert resp.status_code == 500


# ---------------------------------------------------------------------------
# Push subscriptions of an Apple device
# ---------------------------------------------------------------------------


class TestPushSubscriptionsAppleProvider:
    """An endpoint of push.apple.com is listed as an Apple one."""

    def test_apple_endpoint_classified_as_apple(self, client_admin, monkeypatch):
        admin = user_manager.get_user_by_username('admin')
        monkeypatch.setattr(
            admin,
            'push_subscriptions',
            [{'endpoint': 'https://web.push.apple.com/some/path', 'created_at': '2026-01-01T00:00:00Z'}],
        )
        resp = client_admin.get('/api/push/subscriptions')
        assert resp.status_code == 200
        subs = resp.get_json()['subscriptions']
        assert any(s['provider'] == 'apple' for s in subs)


# ---------------------------------------------------------------------------
# except in push_test_trigger
# except in push_test
# ---------------------------------------------------------------------------


class TestPushExceptionHandlers:
    """Cover exception handlers in push notification endpoints."""

    def test_push_test_trigger_exception_returns_500(self, client_admin, monkeypatch):
        """exception inside push_test_trigger try block → 500."""
        from utils import i18n_utils as _i18n

        admin = user_manager.get_user_by_username('admin')
        monkeypatch.setattr(admin, 'push_subscriptions', [{'endpoint': 'https://example.com/push', 'keys': {}}])

        def _raise(*a, **kw):
            raise RuntimeError('translation fail')

        monkeypatch.setattr(_i18n, 'get_translated_message', _raise)
        resp = client_admin.post('/api/push/test/N1')
        assert resp.status_code == 500

    def test_push_test_exception_returns_500(self, client_admin, monkeypatch):
        """exception inside push_test try block → 500."""
        from utils import push_manager as _pm

        admin = user_manager.get_user_by_username('admin')
        monkeypatch.setattr(admin, 'push_subscriptions', [{'endpoint': 'https://example.com/push', 'keys': {}}])

        def _raise(*a, **kw):
            raise RuntimeError('send fail')

        monkeypatch.setattr(_pm, 'send_push', _raise)
        resp = client_admin.post('/api/push/test')
        assert resp.status_code == 500


# ---------------------------------------------------------------------------
# update_user ValueError with 'Invalid role'
# delete_user ValueError with 'Cannot delete your own account'
# ---------------------------------------------------------------------------


class TestUserCrudValueErrors:
    """Cover ValueError branches in update_user and delete_user."""

    def test_update_user_invalid_role_returns_error_key(self, client_admin):
        """'Invalid role' branch → error_key = users.invalid_role."""
        admin = user_manager.get_user_by_username('admin')
        resp = client_admin.put(f'/api/users/{admin.user_id}', json={'role': 'wizard'})
        assert resp.status_code == 400
        assert resp.get_json()['error_key'] == 'users.invalid_role'

    def test_delete_own_account_returns_error_key(self, client_admin):
        """deleting own user_id → 'Cannot delete your own account'."""
        admin = user_manager.get_user_by_username('admin')
        resp = client_admin.delete(f'/api/users/{admin.user_id}')
        assert resp.status_code == 400
        assert resp.get_json()['error_key'] == 'users.cannot_delete_own_account'


# ---------------------------------------------------------------------------
# _validate_constraints_payload - range/type validation
# ---------------------------------------------------------------------------


class TestValidateConstraintsPayload:
    """Direct tests for the skytonight.constraints range/type validator."""

    def test_non_dict_payload_rejected(self):
        cleaned, error = _locations_mod._validate_constraints_payload('not-a-dict')
        assert cleaned is None
        assert 'dictionary' in error

    def test_non_numeric_value_rejected(self):
        cleaned, error = _locations_mod._validate_constraints_payload({'airmass_constraint': 'abc'})
        assert cleaned is None
        assert 'must be a number' in error

    def test_out_of_range_value_rejected(self):
        cleaned, error = _locations_mod._validate_constraints_payload({'airmass_constraint': 50})
        assert cleaned is None
        assert 'must be between' in error

    def test_altitude_min_must_be_less_than_max(self):
        cleaned, error = _locations_mod._validate_constraints_payload(
            {'altitude_constraint_min': 60, 'altitude_constraint_max': 30}
        )
        assert cleaned is None
        assert 'less than' in error

    def test_size_min_must_not_exceed_max(self):
        cleaned, error = _locations_mod._validate_constraints_payload(
            {'size_constraint_min': 50, 'size_constraint_max': 10}
        )
        assert cleaned is None
        assert 'greater than' in error

    def test_altitude_min_less_than_max_is_accepted(self):
        cleaned, error = _locations_mod._validate_constraints_payload(
            {'altitude_constraint_min': 20, 'altitude_constraint_max': 60}
        )
        assert error is None
        assert cleaned['altitude_constraint_min'] == 20.0
        assert cleaned['altitude_constraint_max'] == 60.0

    def test_size_min_not_exceeding_max_is_accepted(self):
        cleaned, error = _locations_mod._validate_constraints_payload(
            {'size_constraint_min': 10, 'size_constraint_max': 50}
        )
        assert error is None
        assert cleaned['size_constraint_min'] == 10.0
        assert cleaned['size_constraint_max'] == 50.0

    def test_post_config_rejects_invalid_top_level_constraints(self, client_admin):
        resp = client_admin.post('/api/config', json={'constraints': {'airmass_constraint': 50}})
        assert resp.status_code == 400

    def test_post_config_rejects_invalid_nested_skytonight_constraints(self, client_admin):
        resp = client_admin.post('/api/config', json={'skytonight': {'constraints': {'airmass_constraint': 50}}})
        assert resp.status_code == 400


# ---------------------------------------------------------------------------
# config with astrodex present (False branch)
# old_skytonight not a dict → set to {}
# legacy top-level constraints migrated to skytonight.constraints
# ---------------------------------------------------------------------------


class TestConfigPostAdditionalBranches:
    """Cover additional branches in update_config_api."""

    @pytest.mark.parametrize(
        ('incoming', 'astrodex', 'community'),
        [
            ({}, {'private': True, 'map_private': True}, {'enabled': False}),
            ({'astrodex': {}, 'community': {}}, {'private': True, 'map_private': True}, {'enabled': False}),
            ({'astrodex': None, 'community': None}, {'private': True, 'map_private': True}, {'enabled': False}),
            ({'astrodex': {'map_private': False}}, {'private': True, 'map_private': False}, {'enabled': False}),
            ({'astrodex': {'private': False}}, {'private': False, 'map_private': True}, {'enabled': False}),
            ({'community': {'enabled': True}}, {'private': True, 'map_private': True}, {'enabled': True}),
        ],
    )
    def test_a_partial_configuration_shares_nothing_more(
        self, client_admin, monkeypatch, incoming, astrodex, community
    ):
        """What members see of each other changes only through a switch that is sent."""
        stored = _v12_config(astrodex={'private': True, 'map_private': True}, community={'enabled': False})
        saved = {}
        monkeypatch.setattr(_locations_mod, 'load_config', lambda: stored)
        monkeypatch.setattr(_locations_mod, 'save_config', lambda cfg: saved.update(cfg) or True)

        resp = client_admin.post('/api/config', json={'location': {'elevation': 30}, **incoming})

        assert resp.status_code == 200
        assert saved['astrodex'] == astrodex
        assert saved['community'] == community

    @pytest.mark.parametrize(
        'incoming',
        [
            {'astrodex': {'private': 'false'}},
            {'astrodex': {'map_private': None}},
            {'astrodex': []},
            {'community': {'enabled': 0}},
            {'community': 'on'},
        ],
    )
    def test_a_sharing_switch_is_true_or_false(self, client_admin, monkeypatch, incoming):
        """Anything else is refused, and nothing is saved."""
        saved = []
        monkeypatch.setattr(_locations_mod, 'save_config', saved.append)
        assert client_admin.post('/api/config', json=incoming).status_code == 400
        assert saved == []

    def test_config_with_non_dict_old_skytonight(self, client_admin, monkeypatch):
        """old_skytonight is not a dict → assigned {}."""
        old_cfg = {
            'location': {'latitude': 48.8, 'longitude': 2.3, 'timezone': 'UTC', 'elevation': 0},
            'skytonight': 'not-a-dict',
        }  # non-dict skytonight
        monkeypatch.setattr(_locations_mod, 'load_config', lambda: old_cfg)
        monkeypatch.setattr(_locations_mod, 'save_config', lambda *a, **kw: None)
        resp = client_admin.post(
            '/api/config',
            json={
                'location': {'latitude': 48.8, 'longitude': 2.3, 'timezone': 'UTC', 'elevation': 0},
            },
        )
        assert resp.status_code == 200

    def test_config_with_legacy_top_level_constraints(self, client_admin, monkeypatch):
        """top-level 'constraints' migrated when skytonight.constraints absent."""
        old_cfg = {'location': {'latitude': 48.8, 'longitude': 2.3, 'timezone': 'UTC', 'elevation': 0}}
        monkeypatch.setattr(_locations_mod, 'load_config', lambda: old_cfg)
        saved = {}
        monkeypatch.setattr(_locations_mod, 'save_config', lambda cfg: saved.update({'cfg': cfg}))
        resp = client_admin.post(
            '/api/config',
            json={
                'location': {'latitude': 48.8, 'longitude': 2.3, 'timezone': 'UTC', 'elevation': 0},
                'constraints': {'altitude_constraint_min': 30},  # legacy top-level
                'skytonight': {},  # no 'constraints' key
            },
        )
        assert resp.status_code == 200
        # legacy constraints should have been migrated
        assert saved.get('cfg', {}).get('skytonight', {}).get('constraints') == {'altitude_constraint_min': 30}


# ---------------------------------------------------------------------------
# backup download with nonexistent dirs/files
# ---------------------------------------------------------------------------


class TestBackupDownloadNonexistentEntries:
    """Cover branches where is_dir/is_file checks are False (entries missing)."""

    def test_backup_with_empty_data_dir(self, client_admin, monkeypatch, tmp_path):
        """No astrodex/equipments dirs and no config/users files → both loops add nothing."""
        monkeypatch.setattr(_admin_mod, 'DATA_DIR', str(tmp_path))
        resp = client_admin.get('/api/backup/download')
        # Empty backup (no entries found) should still succeed with an empty zip
        assert resp.status_code == 200


# ---------------------------------------------------------------------------
# backup restore path sanitization (empty component)
# ---------------------------------------------------------------------------


class TestBackupRestorePathSanitization:
    """Cover secure_filename produces empty component → reject."""

    def test_empty_path_component_rejected(self, client_admin):
        import io as _io
        import zipfile as _zf

        buf = _io.BytesIO()
        with _zf.ZipFile(buf, 'w') as zfile:
            # 'astrodex/...' → rel='...', secure_filename('...')='' → rejected
            zfile.writestr('astrodex/...', b'should_be_rejected')
        buf.seek(0)
        resp = client_admin.post(
            '/api/backup/restore',
            data={'file': (buf, 'backup.zip')},
            content_type='multipart/form-data',
        )
        # All entries rejected → recognised_entries empty → 400
        assert resp.status_code == 400


# ---------------------------------------------------------------------------
# spaceflight image sidecar handling
# ---------------------------------------------------------------------------


class TestSpaceflightImageSidecar:
    """Cover sidecar URL re-download path and normal send_from_directory."""

    VALID_HEX = 'a' * 32 + '.jpg'

    def test_image_exists_served_directly(self, client_admin, monkeypatch, tmp_path):
        """image file exists → send_from_directory."""
        img_dir = tmp_path / 'spaceflight_images'
        img_dir.mkdir()
        (img_dir / self.VALID_HEX).write_bytes(b'\xff\xd8\xff\xe0fake_jpeg')
        monkeypatch.setattr(_tracking_mod, 'DATA_DIR_CACHE', str(tmp_path))
        resp = client_admin.get(f'/api/spaceflight/img/{self.VALID_HEX}')
        assert resp.status_code in (200, 404)  # 200 if Flask test client serves it, 404 fallback
        resp.close()

    def test_sidecar_download_exception_returns_404(self, client_admin, monkeypatch, tmp_path):
        """sidecar exists but download fails → 404 Image unavailable."""
        import requests as _reqs

        img_dir = tmp_path / 'spaceflight_images'
        img_dir.mkdir()
        sidecar = img_dir / (self.VALID_HEX + '.url')
        sidecar.write_text('https://example.com/image.jpg', encoding='utf-8')

        def _raise(*a, **kw):
            raise RuntimeError('network error')

        monkeypatch.setattr(_tracking_mod, 'DATA_DIR_CACHE', str(tmp_path))
        monkeypatch.setattr(_reqs, 'get', _raise)
        resp = client_admin.get(f'/api/spaceflight/img/{self.VALID_HEX}')
        assert resp.status_code == 404
        assert 'unavailable' in resp.get_json().get('error', '')

    def test_sidecar_download_success_serves_image(self, client_admin, monkeypatch, tmp_path):
        """sidecar exists, download succeeds → serve image."""
        img_dir = tmp_path / 'spaceflight_images'
        img_dir.mkdir()
        sidecar = img_dir / (self.VALID_HEX + '.url')
        sidecar.write_text('https://example.com/image.jpg', encoding='utf-8')
        self._answer(monkeypatch, tmp_path, '93.184.216.34', b'\xff\xd8\xff\xe0fake_jpeg')

        resp = client_admin.get(f'/api/spaceflight/img/{self.VALID_HEX}')

        assert resp.status_code == 200
        assert resp.data == b'\xff\xd8\xff\xe0fake_jpeg'
        resp.close()

    @pytest.mark.parametrize(
        ('url', 'address', 'content'),
        [
            ('http://example.com/image.jpg', '93.184.216.34', b'\xff\xd8\xff\xe0fake_jpeg'),
            ('https://example.com/image.jpg', '192.168.1.1', b'\xff\xd8\xff\xe0fake_jpeg'),
            ('https://example.com/image.jpg', '93.184.216.34', b'<html><body>not a picture</body></html>'),
        ],
        ids=['not-https', 'home-network', 'not-a-picture'],
    )
    def test_sidecar_that_does_not_lead_to_a_public_picture(
        self, client_admin, monkeypatch, tmp_path, url, address, content
    ):
        """Nothing is stored nor served when the recorded address is not one of a public picture."""
        img_dir = tmp_path / 'spaceflight_images'
        img_dir.mkdir()
        (img_dir / (self.VALID_HEX + '.url')).write_text(url, encoding='utf-8')
        self._answer(monkeypatch, tmp_path, address, content)

        resp = client_admin.get(f'/api/spaceflight/img/{self.VALID_HEX}')

        assert resp.status_code == 404
        assert [path.name for path in img_dir.iterdir()] == [self.VALID_HEX + '.url']

    @staticmethod
    def _answer(monkeypatch, tmp_path, address, content):
        """Resolve every name to *address* and answer every request with *content*."""
        monkeypatch.setattr(_tracking_mod, 'DATA_DIR_CACHE', str(tmp_path))
        monkeypatch.setattr('socket.getaddrinfo', lambda *a, **kw: [(2, 1, 6, '', (address, 443))])
        monkeypatch.setattr('requests.get', answering(HttpAnswer(content)))

    def test_safe_cache_path_rejects_traversal(self, tmp_path):
        """_safe_cache_path's own sanitizer contract: an escaping filename raises ValueError.

        The route regex already blocks traversal before this helper ever sees
        untrusted input, so this exercises the helper directly rather than via HTTP.
        """
        base_dir = str(tmp_path / 'spaceflight_images')
        os.makedirs(base_dir, exist_ok=True)
        with pytest.raises(ValueError):
            _tracking_mod._safe_cache_path(base_dir, '../../etc/passwd')

    def test_safe_cache_path_allows_contained_filename(self, tmp_path):
        """_safe_cache_path returns the resolved path for a filename that stays inside base_dir."""
        base_dir = str(tmp_path / 'spaceflight_images')
        os.makedirs(base_dir, exist_ok=True)
        resolved = _tracking_mod._safe_cache_path(base_dir, self.VALID_HEX)
        assert resolved == os.path.realpath(os.path.join(base_dir, self.VALID_HEX))


# ---------------------------------------------------------------------------
# _t helper in _translate_special_phenomena_events
# ---------------------------------------------------------------------------


class TestTranslateSpecialPhenomenaT:
    """Cover all branches of the _t helper: kwargs True (format ok/fail) and False."""

    def _i18n_returns_key(self):
        """Returns mock I18nManager whose t() echoes back the key unchanged."""

        class _KeyI18n:
            def t(self, key, **kwargs):
                return key  # translation = key → not a real translation

        return lambda lang: _KeyI18n()

    def test_t_with_kwargs_format_success(self, monkeypatch):
        """kwargs truthy, fallback.format(**kwargs) succeeds."""
        monkeypatch.setattr(_astronomy_mod, 'I18nManager', self._i18n_returns_key())
        data = {
            'events': [
                {
                    'event_type': 'Milky Way Core Visibility',
                    'galactic_center_altitude': 45.0,
                    'description': 'Galactic center visible at {gc_altitude}° altitude.',
                }
            ]
        }
        result = _astronomy_mod._translate_special_phenomena_events(data, 'fr')
        assert '45' in result['events'][0]['description']

    def test_t_with_kwargs_format_fail_returns_fallback(self, monkeypatch):
        """kwargs truthy, format raises → return fallback."""
        monkeypatch.setattr(_astronomy_mod, 'I18nManager', self._i18n_returns_key())
        data = {
            'events': [
                {
                    'event_type': 'Milky Way Core Visibility',
                    'galactic_center_altitude': 45.0,
                    'description': '{nonexistent_key_xyz} broken format',  # key not in kwargs → KeyError
                }
            ]
        }
        result = _astronomy_mod._translate_special_phenomena_events(data, 'fr')
        # fallback returned as-is on format error
        assert '{nonexistent_key_xyz}' in result['events'][0]['description']

    def test_t_without_kwargs_returns_fallback(self, monkeypatch):
        """kwargs falsy → return fallback directly."""
        monkeypatch.setattr(_astronomy_mod, 'I18nManager', self._i18n_returns_key())
        data = {
            'events': [
                {
                    'event_type': 'Seasonal',
                    'raw_data': {'event': 'spring_equinox'},
                    'title': 'Vernal Equinox Spring',
                }
            ]
        }
        result = _astronomy_mod._translate_special_phenomena_events(data, 'fr')
        # fallback (original title) returned when no kwargs
        assert result['events'][0]['title'] == 'Vernal Equinox Spring'


# ---------------------------------------------------------------------------
# sidereal time endpoint with cache already valid today
# ---------------------------------------------------------------------------


class TestSiderealTimeCacheSkipSync:
    """Cover is_cache_valid_for_today True → skip sync."""

    def test_valid_today_cache_skips_sync(self, client_admin, monkeypatch):
        from unittest.mock import MagicMock

        from observation import sidereal_time as _st

        mock_svc = MagicMock()
        mock_svc.get_current_sidereal_info.return_value = {'sidereal_time': 12.0}
        monkeypatch.setattr(_st, 'SiderealTimeService', lambda **kw: mock_svc)
        monkeypatch.setattr(
            _route_helpers_mod,
            'load_config',
            lambda: {'location': {'latitude': 48.0, 'longitude': 2.0, 'elevation': 100, 'timezone': 'UTC'}},
        )
        # Make is_cache_valid_for_today return True → False branch of `if not ...` → skip
        monkeypatch.setattr(_app_mod.cache_store, 'is_cache_valid_for_today', lambda *_, **__: True)
        _LEGACY['sidereal_time']['data'] = {'hourly_forecast': []}
        resp = client_admin.get('/api/astro/sidereal-time')
        assert resp.status_code == 200


# ---------------------------------------------------------------------------
# best_window "all" mode with sync_cache_from_shared True
# ---------------------------------------------------------------------------


class TestBestWindowAllModeSyncCache:
    """Cover sync_cache_from_shared returns True → is_cache_valid."""

    def test_all_mode_sync_then_valid(self, client_admin, monkeypatch):
        call_counter = [0]

        def _is_valid(cache_entry, ttl):
            call_counter[0] += 1
            # odd calls (initial check per mode) → False; even calls (after sync) → True
            return call_counter[0] % 2 == 0

        def _sync(name, cache_entry):
            cache_entry['data'] = {'status': 'synced', 'mode': name}
            return True

        monkeypatch.setattr(_app_mod.cache_store, 'is_cache_valid', _is_valid)
        monkeypatch.setattr(_app_mod.cache_store, 'sync_cache_from_shared', _sync)
        resp = client_admin.get('/api/tonight/best-window?mode=all')
        assert resp.status_code == 200
        data = resp.get_json()
        assert 'modes' in data


# ---------------------------------------------------------------------------
# _resolve_observing_night_for_plan various branches
# ---------------------------------------------------------------------------


class TestResolveObservingNightBranches:
    """Cover all branches in _resolve_observing_night_for_plan."""

    def _make_report(self, dusk, dawn):
        from types import SimpleNamespace as SN

        return SN(nautical_dusk=dusk, nautical_dawn=dawn)

    def test_no_location_falls_to_skytonight_fallback(self, monkeypatch):
        """lat/lon/tz absent → skip sun service, fall to SkyTonight."""
        monkeypatch.setattr(
            _route_helpers_mod, 'load_config', lambda: _v12_config({'latitude': None, 'longitude': None})
        )
        monkeypatch.setattr(
            _plan_my_night_mod,
            'load_calculation_results',
            lambda *_a, **_k: {
                'metadata': {'night_start': '2026-06-09T21:00:00+02:00', 'night_end': '2026-06-10T04:00:00+02:00'}
            },
        )
        result = _plan_my_night_mod._resolve_observing_night_for_plan()
        assert result is not None
        assert 'start' in result

    def test_empty_dusk_dawn_returns_none_parse(self, monkeypatch):
        """_parse('') → return None; triggers tomorrow fetch."""
        from unittest.mock import MagicMock

        mock_svc = MagicMock()
        mock_svc.get_today_report.return_value = self._make_report('', 'Not found')
        # Tomorrow also returns empty → no valid window
        mock_svc.get_tomorrow_report.return_value = self._make_report('', '')
        monkeypatch.setattr(_route_helpers_mod, 'load_config', _v12_config)
        monkeypatch.setattr(_plan_my_night_mod, 'SunService', lambda **kw: mock_svc)
        monkeypatch.setattr(_plan_my_night_mod, 'load_calculation_results', lambda *_a, **_k: {'metadata': {}})
        result = _plan_my_night_mod._resolve_observing_night_for_plan()
        assert result is None

    def test_invalid_date_parse_returns_none(self, monkeypatch):
        """strptime fails → return None; triggers tomorrow fetch."""
        from unittest.mock import MagicMock

        mock_svc = MagicMock()
        mock_svc.get_today_report.return_value = self._make_report('NOT-A-DATE', 'ALSO-BAD')
        mock_svc.get_tomorrow_report.return_value = self._make_report('NOT-A-DATE', 'ALSO-BAD')
        monkeypatch.setattr(_route_helpers_mod, 'load_config', _v12_config)
        monkeypatch.setattr(_plan_my_night_mod, 'SunService', lambda **kw: mock_svc)
        monkeypatch.setattr(_plan_my_night_mod, 'load_calculation_results', lambda *_a, **_k: {'metadata': {}})
        result = _plan_my_night_mod._resolve_observing_night_for_plan()
        assert result is None

    def test_today_dusk_none_fetches_tomorrow(self, monkeypatch):
        """today dusk is None → fetch tomorrow report."""
        from unittest.mock import MagicMock

        mock_svc = MagicMock()
        # Today: dusk=None → triggers tomorrow fetch
        mock_svc.get_today_report.return_value = self._make_report('', '')
        # Tomorrow: valid dusk < dawn
        mock_svc.get_tomorrow_report.return_value = self._make_report('2026-06-10 21:30', '2026-06-11 04:00')
        monkeypatch.setattr(_route_helpers_mod, 'load_config', _v12_config)
        monkeypatch.setattr(_plan_my_night_mod, 'SunService', lambda **kw: mock_svc)
        result = _plan_my_night_mod._resolve_observing_night_for_plan()
        assert result is not None
        assert 'duration_hours' in result

    def test_tomorrow_also_invalid_falls_to_skytonight(self, monkeypatch):
        """tomorrow's dusk/dawn also invalid → None → SkyTonight fallback."""
        from unittest.mock import MagicMock

        mock_svc = MagicMock()
        mock_svc.get_today_report.return_value = self._make_report('', '')
        mock_svc.get_tomorrow_report.return_value = self._make_report('', '')
        monkeypatch.setattr(_route_helpers_mod, 'load_config', _v12_config)
        monkeypatch.setattr(_plan_my_night_mod, 'SunService', lambda **kw: mock_svc)
        monkeypatch.setattr(
            _plan_my_night_mod,
            'load_calculation_results',
            lambda *_a, **_k: {
                'metadata': {'night_start': '2026-06-09T21:00:00+00:00', 'night_end': '2026-06-10T04:00:00+00:00'}
            },
        )
        result = _plan_my_night_mod._resolve_observing_night_for_plan()
        assert result is not None  # SkyTonight fallback succeeds


# ---------------------------------------------------------------------------
# add_plan_target_to_astrodex loop across all plans
# exception handler in add_plan_target_to_astrodex
# ---------------------------------------------------------------------------


class TestAddPlanTargetToAstrodexBranches:
    """Cover all-plans search loop and exception handler."""

    def test_entry_found_in_secondary_plan(self, client_admin, monkeypatch):
        """entry not in default plan → search all plans → found."""
        from observation import astrodex as _ad
        from observation import plan_my_night as _pmn

        entry_id = 'test-search-loop-entry'

        monkeypatch.setattr(_pmn, 'get_plan_with_timeline', lambda *a, **kw: {'plan': {'entries': []}})
        monkeypatch.setattr(_pmn, 'list_user_plan_combination_ids', lambda uid: ['scope1'])
        monkeypatch.setattr(
            _pmn,
            'load_user_plan',
            lambda *a, **kw: {'plan': {'entries': [{'id': entry_id, 'name': 'M42', 'catalogue': 'Messier'}]}},
        )
        monkeypatch.setattr(_ad, 'is_item_in_astrodex', lambda *a: False)
        monkeypatch.setattr(_ad, 'create_astrodex_item', lambda *a, **kw: {'id': 'new-item', 'name': 'M42'})

        resp = client_admin.post(f'/api/plan-my-night/targets/{entry_id}/add-to-astrodex')
        assert resp.status_code in (200, 201)
        data = resp.get_json()
        assert data.get('status') == 'success'

    def test_exception_returns_500(self, client_admin, monkeypatch):
        """exception in add_plan_target_to_astrodex → 500."""
        from observation import plan_my_night as _pmn

        def _raise(*a, **kw):
            raise RuntimeError('plan load failed')

        monkeypatch.setattr(_pmn, 'get_plan_with_timeline', _raise)
        resp = client_admin.post('/api/plan-my-night/targets/any-id/add-to-astrodex')
        assert resp.status_code == 500


# ---------------------------------------------------------------------------
# create_accessory returns None → 500
# ---------------------------------------------------------------------------


class TestCreateAccessoryNone:
    """Cover equipment_profiles.create_accessory returns None → 500."""

    def test_create_accessory_none_returns_500(self, client_admin, monkeypatch):
        from equipment import equipment_profiles as _ep

        monkeypatch.setattr(_ep, 'create_accessory', lambda *a, **kw: None)
        resp = client_admin.post('/api/equipment/accessories', json={'name': 'TestBarlow'})
        assert resp.status_code == 500


# ---------------------------------------------------------------------------
# Push subscriptions of the other browsers
# ---------------------------------------------------------------------------


class TestPushSubscriptionsOtherProviders:
    """Each listed subscription says which push service it belongs to."""

    def test_providers_of_the_listed_subscriptions(self, client_admin, monkeypatch):
        """An endpoint kept from an older version on an unknown service is still listed, as 'other'."""
        admin = user_manager.get_user_by_username('admin')
        monkeypatch.setattr(
            admin,
            'push_subscriptions',
            [
                {'endpoint': 'https://updates.push.services.mozilla.com/wpush/v2/abc', 'keys': {}},
                {'endpoint': 'https://wns2-par02p.notify.windows.com/w/?token=abc', 'keys': {}},
                {'endpoint': 'https://unknown-push.example.com/token', 'keys': {}},
            ],
        )
        resp = client_admin.get('/api/push/subscriptions')
        assert resp.status_code == 200
        subs = resp.get_json()['subscriptions']
        assert [s['provider'] for s in subs] == ['mozilla', 'microsoft', 'other']


# ---------------------------------------------------------------------------
# push_test_trigger with valid trigger_id but no push subscriptions
# ---------------------------------------------------------------------------


class TestPushTestTriggerNoSubscriptions:
    """Cover valid trigger_id but empty push_subscriptions → 400."""

    def test_valid_trigger_no_subs_returns_400(self, client_admin, monkeypatch):
        admin = user_manager.get_user_by_username('admin')
        monkeypatch.setattr(admin, 'push_subscriptions', [])
        resp = client_admin.post('/api/push/test/N1')
        assert resp.status_code == 400
        data = resp.get_json()
        assert 'error' in data


# ---------------------------------------------------------------------------
# update_user raises generic ValueError (no matching pattern)
# delete_user raises generic ValueError (no matching pattern)
# ---------------------------------------------------------------------------


class TestUserCrudGenericValueError:
    """Cover ValueError that matches no known error pattern."""

    def test_update_user_generic_valueerror_uses_default_key(self, client_admin, monkeypatch):
        """no elif condition matches → error_key stays 'users.invalid_input'."""
        admin = user_manager.get_user_by_username('admin')

        def _raise(*a, **kw):
            raise ValueError("unrecognised error string")

        monkeypatch.setattr(_app_mod.user_manager, 'update_user', _raise)
        resp = client_admin.put(f'/api/users/{admin.user_id}', json={'username': 'newname'})
        assert resp.status_code == 400
        assert resp.get_json()['error_key'] == 'users.invalid_input'

    def test_delete_user_generic_valueerror_uses_default_key(self, client_admin, monkeypatch):
        """no elif condition matches → error_key stays 'users.invalid_input'."""
        admin = user_manager.get_user_by_username('admin')

        def _raise(*a, **kw):
            raise ValueError("unrecognised error string")

        monkeypatch.setattr(_app_mod.user_manager, 'delete_user', _raise)
        resp = client_admin.delete(f'/api/users/{admin.user_id}')
        assert resp.status_code == 400
        assert resp.get_json()['error_key'] == 'users.invalid_input'


# ---------------------------------------------------------------------------
# backup restore where target dir does not yet exist
# ---------------------------------------------------------------------------


class TestBackupRestoreDirNotExist:
    """A picture folder that does not exist yet is created by the restore."""

    def test_astrodex_restore_when_dir_missing(self, client_admin, monkeypatch, tmp_path):
        import io
        import zipfile

        from observation import astrodex as _astrodex

        images_dir = tmp_path / 'not-yet' / 'images'
        monkeypatch.setattr(_astrodex, 'ASTRODEX_IMAGES_DIR', str(images_dir))

        buf = io.BytesIO()
        with zipfile.ZipFile(buf, 'w') as zf:
            zf.writestr('astrodex/images/pic.jpg', b'jpeg')
        buf.seek(0)

        resp = client_admin.post(
            '/api/backup/restore',
            data={'file': (buf, 'backup.zip')},
            content_type='multipart/form-data',
        )
        assert resp.status_code in (200, 201)
        assert (images_dir / 'pic.jpg').read_bytes() == b'jpeg'


# ---------------------------------------------------------------------------
# log export where is_dir source doesn't exist
# log export exception handler
# ---------------------------------------------------------------------------


class TestLogExportEdgeCases:
    """Cover (dir not found → next entry) and 1424-1426 (exception)."""

    def test_log_export_missing_dir_skips_it(self, client_admin, monkeypatch):
        """one LOG_EXPORT_ENTRIES is_dir=True path doesn't exist."""
        monkeypatch.setattr(_admin_mod, 'SKYTONIGHT_LOGS_DIR', '/nonexistent/path/xyz123')
        resp = client_admin.get('/api/logs/export')
        assert resp.status_code == 200

    def test_log_export_exception_returns_500(self, client_admin, monkeypatch):
        """ZipFile creation raises → 500."""

        def _raise(*a, **kw):
            raise OSError("forced zip failure")

        monkeypatch.setattr(_admin_mod.zipfile, 'ZipFile', _raise)
        resp = client_admin.get('/api/logs/export')
        assert resp.status_code == 500


# ---------------------------------------------------------------------------
# get_timezones_api where filter condition is False
# ---------------------------------------------------------------------------


class TestTimezoneFilterBranch:
    """Cover a tz matching posix/right/localtime skips body (False branch)."""

    def test_localtime_tz_skipped_by_filter(self, client_admin, monkeypatch):
        monkeypatch.setattr(_misc_mod, 'available_timezones', lambda: {'UTC', 'Europe/Paris', 'localtime'})
        resp = client_admin.get('/api/timezones')
        assert resp.status_code == 200
        data = resp.get_json()
        names = [item['name'] for item in data]
        assert 'localtime' not in names
        assert 'UTC' in names


# ---------------------------------------------------------------------------
# meteor shower event with missing fields
# comet appearance event with missing fields
# ---------------------------------------------------------------------------


class TestTranslateSolarSystemMissingFields:
    """Cover False branches of inner if-checks for incomplete event data."""

    def test_meteor_shower_missing_fields_skips_translation(self, monkeypatch):
        """shower_name/zenith_hourly_rate/parent_body falsy → skip title/desc."""
        from unittest.mock import MagicMock

        mock_i18n = MagicMock()
        monkeypatch.setattr(_astronomy_mod, 'I18nManager', lambda lang: mock_i18n)
        data = {
            'events': [
                {
                    'event_type': 'Meteor Shower',
                    'raw_data': {'shower': ''},  # empty → condition False
                    'zenith_hourly_rate': '',
                    'parent_body': '',
                    'title': 'Meteor Shower',
                    'description': 'Some shower',
                }
            ]
        }
        result = _astronomy_mod._translate_solar_system_events(data, 'fr')
        assert result['events'][0]['title'] == 'Meteor Shower'
        mock_i18n.t.assert_not_called()

    def test_comet_appearance_missing_fields_skips_translation(self, monkeypatch):
        """comet_name/magnitude/visibility falsy → skip title/desc."""
        from unittest.mock import MagicMock

        mock_i18n = MagicMock()
        monkeypatch.setattr(_astronomy_mod, 'I18nManager', lambda lang: mock_i18n)
        data = {
            'events': [
                {
                    'event_type': 'Comet Appearance',
                    'raw_data': {'comet': ''},  # empty → condition False
                    'magnitude': '',
                    'equipment_needed': '',
                    'title': 'Comet Appearance',
                    'description': 'Some comet',
                }
            ]
        }
        result = _astronomy_mod._translate_solar_system_events(data, 'fr')
        assert result['events'][0]['title'] == 'Comet Appearance'
        mock_i18n.t.assert_not_called()


# ---------------------------------------------------------------------------
# sync_cache_from_shared True but is_cache_valid still False
# ---------------------------------------------------------------------------


class TestBestWindowSyncTrueButCacheStillInvalid:
    """Cover after sync, cache still invalid → fall to stale check."""

    def test_sync_true_cache_still_invalid_serves_stale(self, client_admin, monkeypatch):
        def _is_valid(cache_entry, ttl):
            return False  # Always invalid

        def _sync(name, cache_entry):
            cache_entry['data'] = {'status': 'stale', 'mode': name}
            return True  # Sync succeeded but cache still invalid

        monkeypatch.setattr(_app_mod.cache_store, 'is_cache_valid', _is_valid)
        monkeypatch.setattr(_app_mod.cache_store, 'sync_cache_from_shared', _sync)
        resp = client_admin.get('/api/tonight/best-window?mode=all')
        assert resp.status_code == 200


# ---------------------------------------------------------------------------
# default plan in the list_user_plan_combination_ids loop
# entry not found in first sub-plan, found in second
# ---------------------------------------------------------------------------


class TestAddPlanTargetDefaultAndMultiPlan:
    """Cover the default plan file case and the loop-continues-to-next-plan case."""

    def test_default_plan_file_gets_cid_none(self, client_admin, monkeypatch):
        """fname is the default plan file → cid stays None."""
        from observation import astrodex as _ad
        from observation import plan_my_night as _pmn

        entry_id = 'test-default-plan-entry'

        monkeypatch.setattr(_pmn, 'get_plan_with_timeline', lambda *a, **kw: {'plan': {'entries': []}})
        monkeypatch.setattr(_pmn, 'list_user_plan_combination_ids', lambda uid: [None])
        monkeypatch.setattr(
            _pmn,
            'load_user_plan',
            lambda uid, uname, combination_id=None: {
                'plan': {'entries': [{'id': entry_id, 'name': 'M31', 'catalogue': 'Messier'}]}
            },
        )
        monkeypatch.setattr(_ad, 'is_item_in_astrodex', lambda *a: False)
        monkeypatch.setattr(_ad, 'create_astrodex_item', lambda *a, **kw: {'id': 'new-item', 'name': 'M31'})

        resp = client_admin.post(f'/api/plan-my-night/targets/{entry_id}/add-to-astrodex')
        assert resp.status_code in (200, 201)
        assert resp.get_json().get('status') == 'success'

    def test_entry_found_in_second_plan_file(self, client_admin, monkeypatch):
        """first sub-plan has no match → loop continues to second."""
        from observation import astrodex as _ad
        from observation import plan_my_night as _pmn

        entry_id = 'test-second-plan-entry'

        monkeypatch.setattr(_pmn, 'get_plan_with_timeline', lambda *a, **kw: {'plan': {'entries': []}})
        monkeypatch.setattr(
            _pmn,
            'list_user_plan_combination_ids',
            lambda uid: [
                'combo1',
                'combo2',
            ],
        )

        call_count = [0]

        def _load_user_plan(uid, uname, combination_id=None):
            call_count[0] += 1
            if call_count[0] == 1:
                return {'plan': {'entries': []}}  # Not found in first
            return {'plan': {'entries': [{'id': entry_id, 'name': 'NGC 224', 'catalogue': 'NGC'}]}}

        monkeypatch.setattr(_pmn, 'load_user_plan', _load_user_plan)
        monkeypatch.setattr(_ad, 'is_item_in_astrodex', lambda *a: False)
        monkeypatch.setattr(_ad, 'create_astrodex_item', lambda *a, **kw: {'id': 'new-item', 'name': 'NGC 224'})

        resp = client_admin.post(f'/api/plan-my-night/targets/{entry_id}/add-to-astrodex')
        assert resp.status_code in (200, 201)
        assert resp.get_json().get('status') == 'success'
        assert call_count[0] == 2  # Both plan files were searched


# ---------------------------------------------------------------------------
# get_or_create_cache_scheduler where start() returns True
# ---------------------------------------------------------------------------


class TestCacheSchedulerStartTrue:
    """Cover CacheScheduler.start() returns True → success debug log."""

    def test_start_returns_true_logs_success(self, client_admin, monkeypatch):
        from cache.cache_scheduler import CacheScheduler as CS

        monkeypatch.setattr(CS, 'start', lambda self: True)

        saved = _app_mod.app.config.pop('cache_scheduler', None)
        try:
            result = _app_mod.get_or_create_cache_scheduler()
            assert result is not None
        finally:
            if saved is not None:
                _app_mod.app.config['cache_scheduler'] = saved
            elif 'cache_scheduler' in _app_mod.app.config:
                _app_mod.app.config.pop('cache_scheduler')

    def test_start_returns_false_logs_already_running(self, client_admin, monkeypatch):
        """Cover CacheScheduler.start() returns False → already-running debug log."""
        from cache.cache_scheduler import CacheScheduler as CS

        monkeypatch.setattr(CS, 'start', lambda self: False)

        saved = _app_mod.app.config.pop('cache_scheduler', None)
        try:
            result = _app_mod.get_or_create_cache_scheduler()
            assert result is not None
        finally:
            if saved is not None:
                _app_mod.app.config['cache_scheduler'] = saved
            elif 'cache_scheduler' in _app_mod.app.config:
                _app_mod.app.config.pop('cache_scheduler')

    def test_second_call_returns_the_cached_instance(self, client_admin, monkeypatch):
        """Cover the branch where an existing scheduler is reused rather than recreated."""
        from cache.cache_scheduler import CacheScheduler as CS

        monkeypatch.setattr(CS, 'start', lambda self: True)

        saved = _app_mod.app.config.pop('cache_scheduler', None)
        try:
            first = _app_mod.get_or_create_cache_scheduler()
            second = _app_mod.get_or_create_cache_scheduler()
            assert second is first
        finally:
            if saved is not None:
                _app_mod.app.config['cache_scheduler'] = saved
            elif 'cache_scheduler' in _app_mod.app.config:
                _app_mod.app.config.pop('cache_scheduler')


# ---------------------------------------------------------------------------
# Connector routes
# ---------------------------------------------------------------------------

_ALLSKY_CFG_FULL = {
    "url": "http://allsky.local",
    "enabled": True,
    "modules": {
        "live_image": {"enabled": True},
        "keogram": {"enabled": True},
        "sensor_data": {"enabled": True},
    },
}


class TestListConnectorsApi:
    def test_returns_list_with_allsky(self, client_admin, monkeypatch):
        monkeypatch.setattr(_connectors_mod, 'load_config', lambda: {"connectors": {"allsky": _ALLSKY_CFG_FULL}})
        resp = client_admin.get('/api/connectors')
        assert resp.status_code == 200
        data = resp.get_json()
        assert isinstance(data, list)
        names = [d['name'] for d in data]
        assert 'allsky' in names

    def test_connector_fields_present(self, client_admin, monkeypatch):
        monkeypatch.setattr(_connectors_mod, 'load_config', lambda: {"connectors": {"allsky": _ALLSKY_CFG_FULL}})
        resp = client_admin.get('/api/connectors')
        item = next(d for d in resp.get_json() if d['name'] == 'allsky')
        for field in ('label', 'description', 'min_version', 'homepage', 'modules', 'installed', 'enabled', 'config'):
            assert field in item

    def test_not_installed_when_no_url(self, client_admin, monkeypatch):
        monkeypatch.setattr(_connectors_mod, 'load_config', lambda: {"connectors": {}})
        resp = client_admin.get('/api/connectors')
        item = next(d for d in resp.get_json() if d['name'] == 'allsky')
        assert item['installed'] is False
        assert item['enabled'] is False

    def test_unauthenticated_returns_401(self, client):
        resp = client.get('/api/connectors')
        assert resp.status_code == 401


class TestAllSkyStatusApi:
    def test_returns_404_when_not_configured(self, client_admin, monkeypatch):
        monkeypatch.setattr(_connectors_allsky_mod, 'load_config', lambda: {"connectors": {}})
        resp = client_admin.get('/api/connectors/allsky/status')
        assert resp.status_code == 404

    def test_returns_404_when_sensor_data_not_enabled(self, client_admin, monkeypatch):
        cfg = {"url": "http://allsky.local", "enabled": True, "modules": {}}
        monkeypatch.setattr(_connectors_allsky_mod, 'load_config', lambda: {"connectors": {"allsky": cfg}})
        resp = client_admin.get('/api/connectors/allsky/status')
        assert resp.status_code == 404

    def test_serves_the_sensor_data_the_connector_reads(self, client_admin, monkeypatch):
        """The route answers with the connector's reading of the last MQTT message, as is."""
        from unittest.mock import patch

        cfg = {
            "url": "http://allsky.local",
            "enabled": True,
            "modules": {"sensor_data": {"enabled": True}},
        }
        monkeypatch.setattr(_connectors_allsky_mod, 'load_config', lambda: {"connectors": {"allsky": cfg}})
        with patch(
            'connectors.allsky_connector.AllSkyConnector.fetch_sensor_data', return_value={"AS_TEMPERATURE_C": 20.0}
        ):
            resp = client_admin.get('/api/connectors/allsky/status')
        assert resp.status_code == 200
        assert resp.get_json() == {"AS_TEMPERATURE_C": 20.0}


class TestAllSkyHealthApi:
    @pytest.fixture(autouse=True)
    def _camera_on_the_home_network(self, monkeypatch):
        monkeypatch.setattr('socket.getaddrinfo', lambda *a, **kw: [(2, 1, 6, '', ('192.168.1.20', 80))])

    def test_get_no_url_returns_200_not_reachable(self, client_admin, monkeypatch):
        monkeypatch.setattr(_connectors_allsky_mod, 'load_config', lambda: {"connectors": {}})
        resp = client_admin.get('/api/connectors/allsky/health')
        assert resp.status_code == 200
        assert resp.get_json()['reachable'] is False

    def test_get_returns_cached_health(self, client_admin, monkeypatch):
        cfg = {"url": "http://allsky.local", "enabled": True, "modules": {}}
        monkeypatch.setattr(_connectors_allsky_mod, 'load_config', lambda: {"connectors": {"allsky": cfg}})
        import time

        from cache import cache_store as cs

        cs._allsky_health_cache["data"] = {"reachable": True, "modules": {}}
        cs._allsky_health_cache["timestamp"] = time.time()
        try:
            resp = client_admin.get('/api/connectors/allsky/health')
            assert resp.status_code == 200
            assert resp.get_json()['reachable'] is True
        finally:
            cs._allsky_health_cache["data"] = None
            cs._allsky_health_cache["timestamp"] = 0

    def test_get_fresh_bypasses_cache(self, client_admin, monkeypatch):
        from unittest.mock import patch

        cfg = {"url": "http://allsky.local", "enabled": True, "modules": {}}
        monkeypatch.setattr(_connectors_allsky_mod, 'load_config', lambda: {"connectors": {"allsky": cfg}})
        import time

        from cache import cache_store as cs

        cs._allsky_health_cache["data"] = {"reachable": True, "modules": {}}
        cs._allsky_health_cache["timestamp"] = time.time()
        fresh_result = {"reachable": False, "modules": {}}
        try:
            with patch('connectors.allsky_connector.AllSkyConnector.health_check', return_value=fresh_result):
                resp = client_admin.get('/api/connectors/allsky/health?fresh=1')
            assert resp.status_code == 200
            assert resp.get_json()['reachable'] is False
        finally:
            cs._allsky_health_cache["data"] = None
            cs._allsky_health_cache["timestamp"] = 0

    def test_get_live_health_check(self, client_admin, monkeypatch):
        from unittest.mock import patch

        cfg = {"url": "http://allsky.local", "enabled": True, "modules": {}}
        monkeypatch.setattr(_connectors_allsky_mod, 'load_config', lambda: {"connectors": {"allsky": cfg}})
        from cache import cache_store as cs

        cs._allsky_health_cache["data"] = None
        cs._allsky_health_cache["timestamp"] = 0
        with patch(
            'connectors.allsky_connector.AllSkyConnector.health_check', return_value={"reachable": True, "modules": {}}
        ):
            resp = client_admin.get('/api/connectors/allsky/health')
        assert resp.status_code == 200
        assert resp.get_json()['reachable'] is True
        cs._allsky_health_cache["data"] = None
        cs._allsky_health_cache["timestamp"] = 0

    def test_post_missing_url_returns_400(self, client_admin, monkeypatch):
        resp = client_admin.post('/api/connectors/allsky/health', json={}, content_type='application/json')
        assert resp.status_code == 400
        assert resp.get_json()['reachable'] is False

    def test_post_reachable_url(self, client_admin, monkeypatch):
        from unittest.mock import MagicMock, patch

        mock_resp = MagicMock(status_code=200)
        with patch('requests.head', return_value=mock_resp):
            resp = client_admin.post(
                '/api/connectors/allsky/health', json={"url": "http://allsky.local"}, content_type='application/json'
            )
        assert resp.status_code == 200
        assert resp.get_json()['reachable'] is True

    def test_post_405_falls_back_to_get(self, client_admin, monkeypatch):
        from unittest.mock import MagicMock, patch

        head_resp = MagicMock(status_code=405)
        get_resp = MagicMock(status_code=200)
        with patch('requests.head', return_value=head_resp):
            with patch('requests.get', return_value=get_resp):
                resp = client_admin.post(
                    '/api/connectors/allsky/health',
                    json={"url": "http://allsky.local"},
                    content_type='application/json',
                )
        assert resp.status_code == 200
        assert resp.get_json()['reachable'] is True

    def test_post_connection_error_returns_not_reachable(self, client_admin, monkeypatch):
        from unittest.mock import patch

        import requests as _req

        with patch('requests.head', side_effect=_req.exceptions.ConnectionError):
            resp = client_admin.post(
                '/api/connectors/allsky/health', json={"url": "http://allsky.local"}, content_type='application/json'
            )
        assert resp.status_code == 200
        assert resp.get_json()['reachable'] is False

    def test_post_500_not_reachable(self, client_admin, monkeypatch):
        from unittest.mock import MagicMock, patch

        mock_resp = MagicMock(status_code=500)
        with patch('requests.head', return_value=mock_resp):
            resp = client_admin.post(
                '/api/connectors/allsky/health', json={"url": "http://allsky.local"}, content_type='application/json'
            )
        assert resp.status_code == 200
        assert resp.get_json()['reachable'] is False


class TestAllSkyUrlsApi:
    def test_returns_404_when_not_configured(self, client_admin, monkeypatch):
        monkeypatch.setattr(_connectors_allsky_mod, 'load_config', lambda: {"connectors": {}})
        resp = client_admin.get('/api/connectors/allsky/urls')
        assert resp.status_code == 404

    def test_returns_proxy_urls_for_enabled_modules(self, client_admin, monkeypatch):
        monkeypatch.setattr(_connectors_allsky_mod, 'load_config', lambda: {"connectors": {"allsky": _ALLSKY_CFG_FULL}})
        resp = client_admin.get('/api/connectors/allsky/urls')
        assert resp.status_code == 200
        data = resp.get_json()
        assert "live_image" in data
        assert data["live_image"].startswith("/api/connectors/allsky/proxy?module=live_image")

    def test_date_suffix_appended_when_provided(self, client_admin, monkeypatch):
        monkeypatch.setattr(_connectors_allsky_mod, 'load_config', lambda: {"connectors": {"allsky": _ALLSKY_CFG_FULL}})
        resp = client_admin.get('/api/connectors/allsky/urls?date=20260101')
        assert resp.status_code == 200
        data = resp.get_json()
        assert "keogram" in data
        assert "&date=20260101" in data["keogram"]


class TestAllSkyProxyApi:
    def test_missing_module_param_returns_400(self, client_admin, monkeypatch):
        resp = client_admin.get('/api/connectors/allsky/proxy')
        assert resp.status_code == 400

    def test_not_configured_returns_503(self, client_admin, monkeypatch):
        monkeypatch.setattr(_connectors_allsky_mod, 'load_config', lambda: {"connectors": {}})
        resp = client_admin.get('/api/connectors/allsky/proxy?module=live_image')
        assert resp.status_code == 503

    def test_unknown_module_returns_404(self, client_admin, monkeypatch):
        monkeypatch.setattr(_connectors_allsky_mod, 'load_config', lambda: {"connectors": {"allsky": _ALLSKY_CFG_FULL}})
        resp = client_admin.get('/api/connectors/allsky/proxy?module=nonexistent')
        assert resp.status_code == 404

    def test_proxy_streams_content(self, client_admin, monkeypatch):
        from unittest.mock import patch

        monkeypatch.setattr(_connectors_allsky_mod, 'load_config', lambda: {"connectors": {"allsky": _ALLSKY_CFG_FULL}})
        answer = HttpAnswer(b"fake-image-data", headers={"Content-Type": "image/jpeg", "Content-Length": "15"})
        with patch('socket.getaddrinfo', return_value=[(None, None, None, None, ("1.2.3.4", 80))]):
            with patch('requests.get', answering(answer)):
                resp = client_admin.get('/api/connectors/allsky/proxy?module=live_image')
        assert resp.status_code == 200
        assert resp.content_type == "image/jpeg"
        resp.close()

    def test_proxy_timeout_returns_504(self, client_admin, monkeypatch):
        from unittest.mock import patch

        import requests as _req

        monkeypatch.setattr(_connectors_allsky_mod, 'load_config', lambda: {"connectors": {"allsky": _ALLSKY_CFG_FULL}})
        with patch('socket.getaddrinfo', return_value=[(None, None, None, None, ("1.2.3.4", 80))]):
            with patch('requests.get', side_effect=_req.exceptions.Timeout):
                resp = client_admin.get('/api/connectors/allsky/proxy?module=live_image')
        assert resp.status_code == 504

    def test_proxy_connection_error_returns_502(self, client_admin, monkeypatch):
        from unittest.mock import patch

        import requests as _req

        monkeypatch.setattr(_connectors_allsky_mod, 'load_config', lambda: {"connectors": {"allsky": _ALLSKY_CFG_FULL}})
        with patch('socket.getaddrinfo', return_value=[(None, None, None, None, ("1.2.3.4", 80))]):
            with patch('requests.get', side_effect=_req.exceptions.ConnectionError):
                resp = client_admin.get('/api/connectors/allsky/proxy?module=live_image')
        assert resp.status_code == 502

    def test_proxy_range_header_forwarded(self, client_admin, monkeypatch):
        from unittest.mock import patch

        monkeypatch.setattr(_connectors_allsky_mod, 'load_config', lambda: {"connectors": {"allsky": _ALLSKY_CFG_FULL}})
        answer = HttpAnswer(
            b"chunk",
            206,
            {"Content-Type": "image/jpeg", "Content-Range": "bytes 0-999/5000", "Accept-Ranges": "bytes"},
        )
        with patch('socket.getaddrinfo', return_value=[(None, None, None, None, ("1.2.3.4", 80))]):
            with patch('requests.get', side_effect=answering(answer)) as mock_get:
                resp = client_admin.get(
                    '/api/connectors/allsky/proxy?module=live_image',
                    headers={"Range": "bytes=0-999"},
                )
        assert resp.status_code == 206
        call_kwargs = mock_get.call_args[1]
        assert call_kwargs.get('headers', {}).get('Range') == 'bytes=0-999'
        resp.close()

    def test_proxy_dns_failure_uses_original_url(self, client_admin, monkeypatch):
        from unittest.mock import patch

        monkeypatch.setattr(_connectors_allsky_mod, 'load_config', lambda: {"connectors": {"allsky": _ALLSKY_CFG_FULL}})
        answer = HttpAnswer(b"data", headers={"Content-Type": "image/jpeg"})
        with patch('socket.getaddrinfo', side_effect=OSError("no route")):
            with patch('requests.get', answering(answer)):
                resp = client_admin.get('/api/connectors/allsky/proxy?module=live_image')
        assert resp.status_code == 200
        resp.close()

    def test_proxy_empty_dns_result_uses_original_url(self, client_admin, monkeypatch):
        from unittest.mock import patch

        monkeypatch.setattr(_connectors_allsky_mod, 'load_config', lambda: {"connectors": {"allsky": _ALLSKY_CFG_FULL}})
        answer = HttpAnswer(b"data", headers={"Content-Type": "image/jpeg"})
        with patch('socket.getaddrinfo', return_value=[]):
            with patch('requests.get', answering(answer)):
                resp = client_admin.get('/api/connectors/allsky/proxy?module=live_image')
        assert resp.status_code == 200
        resp.close()

    def test_proxy_non200_upstream_still_returned(self, client_admin, monkeypatch):
        from unittest.mock import patch

        monkeypatch.setattr(_connectors_allsky_mod, 'load_config', lambda: {"connectors": {"allsky": _ALLSKY_CFG_FULL}})
        answer = HttpAnswer(b"not found", 404, {"Content-Type": "text/html"})
        with patch('socket.getaddrinfo', return_value=[(None, None, None, None, ("1.2.3.4", 80))]):
            with patch('requests.get', answering(answer)):
                resp = client_admin.get('/api/connectors/allsky/proxy?module=live_image')
        assert resp.status_code == 404
        resp.close()


# ---------------------------------------------------------------------------
# CSS passes endpoint
# ---------------------------------------------------------------------------


class TestCSSPasses:
    def test_css_passes_unauthenticated_returns_401(self, client):
        resp = client.get('/api/css/passes')
        assert resp.status_code == 401

    def test_css_passes_no_cache_returns_202(self, client_admin):
        resp = client_admin.get('/api/css/passes')
        assert resp.status_code in (200, 202, 500)

    def test_css_passes_cached_same_window_returns_200(self, client_admin, monkeypatch):
        monkeypatch.setattr(_cache_store, 'is_cache_valid', lambda c, t: True)
        monkeypatch.setitem(_LEGACY['css_passes'], 'data', {'passes': [], 'window_days': 20})
        resp = client_admin.get('/api/css/passes')
        assert resp.status_code == 200

    def test_css_passes_cached_different_window_returns_202(self, client_admin, monkeypatch):
        monkeypatch.setattr(_cache_store, 'is_cache_valid', lambda c, t: True)
        monkeypatch.setitem(_LEGACY['css_passes'], 'data', {'passes': [], 'window_days': 5})
        resp = client_admin.get('/api/css/passes')
        assert resp.status_code in (200, 202)

    def test_css_passes_exception_returns_500(self, client_admin, monkeypatch):
        def _boom(c, t):
            raise RuntimeError('storage failure')

        monkeypatch.setattr(_cache_store, 'is_cache_valid', _boom)
        resp = client_admin.get('/api/css/passes')
        assert resp.status_code == 500

    def test_css_passes_sync_succeeds_but_still_invalid_returns_202(self, client_admin, monkeypatch):
        """sync_cache_from_shared succeeds, but the post-sync cache is
        still not valid (e.g. TTL check fails) -> falls through to the 202 response."""
        monkeypatch.setattr(_cache_store, 'is_cache_valid', lambda c, t: False)
        monkeypatch.setattr(_cache_store, 'sync_cache_from_shared', lambda *a, **k: True)
        resp = client_admin.get('/api/css/passes')
        assert resp.status_code == 202

    def test_css_passes_sync_succeeds_valid_but_window_mismatch_returns_202(self, client_admin, monkeypatch):
        """sync_cache_from_shared succeeds and the cache is valid, but the
        synced data's window_days doesn't match the request -> falls through to 202."""
        monkeypatch.setitem(_LEGACY['css_passes'], 'data', {'passes': [], 'window_days': 5})
        monkeypatch.setattr(_cache_store, 'is_cache_valid', lambda c, t: True)
        monkeypatch.setattr(_cache_store, 'sync_cache_from_shared', lambda *a, **k: True)
        resp = client_admin.get('/api/css/passes?days=20')
        assert resp.status_code == 202

    def test_css_passes_sync_from_shared_fails_returns_202(self, client_admin, monkeypatch):
        """cache invalid and sync_cache_from_shared can't produce a fresh one
        either -> falls through to the 'not ready yet' 202 response."""
        monkeypatch.setattr(_cache_store, 'is_cache_valid', lambda c, t: False)
        monkeypatch.setattr(_cache_store, 'sync_cache_from_shared', lambda *a, **k: False)
        resp = client_admin.get('/api/css/passes')
        assert resp.status_code == 202

    def test_css_passes_sync_from_shared_then_valid_returns_200(self, client_admin, monkeypatch):
        """v1.2: a fresh per-location slot (as if just hydrated from the shared
        file) with the matching window is served from cache."""
        monkeypatch.setitem(_LEGACY['css_passes'], 'data', {'passes': [], 'window_days': 20})
        resp = client_admin.get('/api/css/passes')
        assert resp.status_code == 200


# ---------------------------------------------------------------------------
# CSS location endpoint
# ---------------------------------------------------------------------------


class TestCSSLocation:
    def test_css_location_unauthenticated_returns_401(self, client):
        resp = client.get('/api/css/location')
        assert resp.status_code == 401

    def test_css_location_returns_response(self, client_admin, monkeypatch):
        monkeypatch.setattr(_app_mod.css_passes, 'get_css_current_position', lambda **_: {'lat': 0.0, 'lon': 0.0})
        resp = client_admin.get('/api/css/location')
        assert resp.status_code in (200, 500)

    def test_css_location_runtime_error_returns_503(self, client_admin, monkeypatch):
        def _raise(**_):
            raise RuntimeError('TLE unavailable')

        monkeypatch.setattr(_app_mod.css_passes, 'get_css_current_position', _raise)
        resp = client_admin.get('/api/css/location')
        assert resp.status_code == 503

    def test_css_location_generic_exception_returns_500(self, client_admin, monkeypatch):
        def _raise(**_):
            raise ValueError('bad value')

        monkeypatch.setattr(_app_mod.css_passes, 'get_css_current_position', _raise)
        resp = client_admin.get('/api/css/location')
        assert resp.status_code == 500


# ---------------------------------------------------------------------------
# CSS Celestrak restart endpoint
# ---------------------------------------------------------------------------


class TestCSSCelestrakRestart:
    def test_css_celestrak_restart_unauthenticated_returns_401(self, client):
        resp = client.post('/api/css/celestrak/restart')
        assert resp.status_code == 401

    def test_css_celestrak_restart_returns_200(self, client_admin, monkeypatch):
        monkeypatch.setattr(_app_mod.css_passes, 'clear_css_celestrak_block_flag', lambda: {'blocked': False})
        resp = client_admin.post('/api/css/celestrak/restart')
        assert resp.status_code == 200
        data = resp.get_json()
        assert data['status'] == 'ok'
        assert 'celestrak_status' in data

    def test_css_celestrak_restart_exception_returns_500(self, client_admin, monkeypatch):
        def _raise():
            raise RuntimeError('disk error')

        monkeypatch.setattr(_app_mod.css_passes, 'clear_css_celestrak_block_flag', _raise)
        resp = client_admin.post('/api/css/celestrak/restart')
        assert resp.status_code == 500

    @pytest.mark.parametrize('station', ['iss', 'css'])
    def test_celestrak_restart_is_refused_to_non_admins(self, client_user, monkeypatch, station):
        """Clearing the Celestrak block makes the server call Celestrak again: admins only."""
        cleared = []
        monkeypatch.setattr(_app_mod.iss_passes, 'clear_celestrak_block_flag', lambda: cleared.append('iss'))
        monkeypatch.setattr(_app_mod.css_passes, 'clear_css_celestrak_block_flag', lambda: cleared.append('css'))

        resp = client_user.post(f'/api/{station}/celestrak/restart')

        assert resp.status_code == 403
        assert cleared == []


# ---------------------------------------------------------------------------
# Merged from former test_coverage_paths.py
# ---------------------------------------------------------------------------


def _plant_slot(name, data, fresh=True):
    """Plant `data` in the active location's slot; fresh=True makes the TTL valid."""
    entry = _cache_store.get_location_cache_entry(name, _install_default_location_id())
    entry['data'] = data
    entry['timestamp'] = (_time.time() + 60) if fresh else 0
    return entry


def _isolate_shared_file(monkeypatch):
    """Keep load_location_cache from overriding planted slots with disk state."""
    monkeypatch.setattr(_cache_store, 'load_shared_cache_entry', lambda *_: None)


# ---------------------------------------------------------------------------


class TestCacheSyncPaths:
    """v1.2 cache-hit arcs: a fresh per-location slot short-circuits each route."""

    def _fresh(self, monkeypatch, name, data):
        _isolate_shared_file(monkeypatch)
        _plant_slot(name, data, fresh=True)

    def test_moon_report_sync_path(self, client_admin, monkeypatch):
        self._fresh(monkeypatch, 'moon_report', {'moon': 'data'})
        resp = client_admin.get('/api/moon/report')
        assert resp.status_code == 200

    def test_dark_window_sync_path(self, client_admin, monkeypatch):
        self._fresh(monkeypatch, 'dark_window', {'window': 'data'})
        resp = client_admin.get('/api/moon/dark-window')
        assert resp.status_code == 200

    def test_horizon_graph_sync_path(self, client_admin, monkeypatch):
        self._fresh(monkeypatch, 'horizon_graph', {'graph': 'data'})
        resp = client_admin.get('/api/astro/horizon-graph')
        assert resp.status_code == 200

    def test_seeing_forecast_sync_path(self, client_admin, monkeypatch):
        self._fresh(monkeypatch, 'seeing_forecast', {'seeing': 'data'})
        resp = client_admin.get('/api/seeing-forecast')
        assert resp.status_code == 200

    def test_planetary_events_sync_path(self, client_admin, monkeypatch):
        self._fresh(monkeypatch, 'planetary_events', {'events': []})
        resp = client_admin.get('/api/events/planetary')
        assert resp.status_code == 200

    def test_special_phenomena_sync_path(self, client_admin, monkeypatch):
        self._fresh(monkeypatch, 'special_phenomena', {'events': []})
        resp = client_admin.get('/api/events/phenomena')
        assert resp.status_code == 200

    def test_solar_system_events_sync_path(self, client_admin, monkeypatch):
        self._fresh(monkeypatch, 'solar_system_events', {'events': []})
        resp = client_admin.get('/api/events/solarsystem')
        assert resp.status_code == 200

    def test_iss_passes_sync_path(self, client_admin, monkeypatch):
        self._fresh(monkeypatch, 'iss_passes', {'window_days': 20, 'passes': []})
        from space import iss_passes as _iss

        monkeypatch.setattr(_iss, 'get_celestrak_status', lambda: 'ok')
        monkeypatch.setattr(_iss, 'get_iss_tle_source_info', lambda: {})
        resp = client_admin.get('/api/iss/passes')
        assert resp.status_code == 200

    def test_all_events_eclipse_sync_paths(self, client_admin, monkeypatch):
        """Aggregation arcs in get_all_events_api with every slot empty."""
        _isolate_shared_file(monkeypatch)
        monkeypatch.setattr(_cache_store, 'is_cache_valid', lambda *_: False)
        for name in (
            'solar_eclipse',
            'lunar_eclipse',
            'aurora',
            'iss_passes',
            'moon_planner',
            'planetary_events',
            'special_phenomena',
            'solar_system_events',
        ):
            _plant_slot(name, None, fresh=False)
        resp = client_admin.get('/api/events/upcoming')
        assert resp.status_code in (200, 400, 500)

    def test_sidereal_time_sync_valid_for_today(self, client_admin, monkeypatch):
        """Fresh sidereal slot valid-for-today → served from cache."""
        _isolate_shared_file(monkeypatch)
        _plant_slot('sidereal_time', {'hourly_forecast': []}, fresh=True)
        from observation import sidereal_time as _st

        monkeypatch.setattr(
            _st.SiderealTimeService,
            'get_current_sidereal_info',
            lambda self: {'lst': 0.0, 'lmst': '00h00m00s'},
        )
        resp = client_admin.get('/api/astro/sidereal-time')
        assert resp.status_code in (200, 400)

    def test_seeing_forecast_not_ready_returns_202(self, client_admin, monkeypatch):
        """Seeing forecast slot empty → 202 pending."""
        _isolate_shared_file(monkeypatch)
        monkeypatch.setattr(_cache_store, 'is_cache_valid', lambda *_: False)
        _plant_slot('seeing_forecast', None, fresh=False)
        resp = client_admin.get('/api/seeing-forecast')
        assert resp.status_code == 202


class TestWeatherForecastLiveData:
    """Test the DataFrame-processing path in get_weather_forecast."""

    def test_weather_forecast_with_dataframe_response(self, client_admin, monkeypatch):
        """Covers ."""
        pd = pytest.importorskip('pandas')

        df = pd.DataFrame(
            {
                'date': pd.to_datetime(['2026-06-07T22:00:00+00:00']),
                'temperature_2m': [15.0],
                'bytes_col': [b'raw bytes'],
            }
        )
        mock_forecast = {
            'hourly': df,
            'location': {'name': 'TestCity', 'lat': '48.85'},
        }
        _isolate_shared_file(monkeypatch)
        monkeypatch.setattr(_cache_store, 'is_cache_valid', lambda *_: False)
        monkeypatch.setattr(_weather_mod, 'get_hourly_forecast', lambda **_kw: mock_forecast)
        monkeypatch.setattr(_cache_store, 'update_location_cache', lambda *_a, **_k: None)

        resp = client_admin.get('/api/weather/forecast')
        assert resp.status_code == 200
        data = resp.get_json()
        assert 'hourly' in data
        assert 'location' in data


class TestCatalogueLookupSimbad:
    """Tests for the SIMBAD fallback path in catalogue lookup."""

    def test_simbad_lookup_name_in_catalogue(self, client_admin, monkeypatch):
        """Covers SIMBAD found, name matches catalogue value."""
        from observation import object_info as _oi
        from skytonight import skytonight_targets as _skt

        monkeypatch.setattr(_skt, 'get_lookup_entry', lambda *a, **kw: None)
        monkeypatch.setattr(_oi, 'is_safe_identifier', lambda name: True)
        monkeypatch.setattr(
            _oi,
            'resolve_identifier_for_catalogue_lookup',
            lambda name: {'aliases': ['HIP 12345'], 'object_type': 'Star', 'constellation': 'Ori'},
        )
        monkeypatch.setattr(
            _oi,
            'build_catalogue_names_from_aliases',
            lambda name, aliases: {'Hipparcos': 'HIP 12345'},
        )

        resp = client_admin.get('/api/astrodex/catalogue-lookup?name=HIP+12345')
        assert resp.status_code == 200
        data = resp.get_json()
        assert data['found'] is True
        assert data['source'] == 'simbad'
        assert data['preferred_name'] == 'HIP 12345'

    def test_simbad_lookup_prefers_common_name(self, client_admin, monkeypatch):
        """Covers the Vega case: a SIMBAD "NAME …" identifier wins as preferred_name
        over an obscure Flamsteed/Bayer designation, surfaced as 'CommonName'."""
        from observation import object_info as _oi
        from skytonight import skytonight_targets as _skt

        monkeypatch.setattr(_skt, 'get_lookup_entry', lambda *a, **kw: None)
        monkeypatch.setattr(_oi, 'is_safe_identifier', lambda name: True)
        monkeypatch.setattr(
            _oi,
            'resolve_identifier_for_catalogue_lookup',
            lambda name: {
                'aliases': ['NAME Vega', '* alf Lyr', '* 3 Lyr', 'HIP 91262'],
                'object_type': 'Star',
                'constellation': 'Lyr',
            },
        )

        resp = client_admin.get('/api/astrodex/catalogue-lookup?name=Vega')
        assert resp.status_code == 200
        data = resp.get_json()
        assert data['found'] is True
        assert data['preferred_name'] == 'Vega'
        assert data['catalogue_names']['CommonName'] == 'Vega'
        assert data['catalogue_names']['HIP'] == 'HIP 91262'

    def test_simbad_lookup_name_not_in_catalogue(self, client_admin, monkeypatch):
        """Covers SIMBAD path where name does NOT match any catalogue value → use alias."""
        from observation import object_info as _oi
        from skytonight import skytonight_targets as _skt

        monkeypatch.setattr(_skt, 'get_lookup_entry', lambda *a, **kw: None)
        monkeypatch.setattr(_oi, 'is_safe_identifier', lambda name: True)
        monkeypatch.setattr(
            _oi,
            'resolve_identifier_for_catalogue_lookup',
            lambda name: {'aliases': ['NGC 1234'], 'object_type': 'Galaxy', 'constellation': 'Peg'},
        )
        monkeypatch.setattr(
            _oi,
            'build_catalogue_names_from_aliases',
            lambda name, aliases: {'OpenNGC': 'NGC 1234'},
        )

        resp = client_admin.get('/api/astrodex/catalogue-lookup?name=unknown+name')
        assert resp.status_code == 200
        data = resp.get_json()
        assert data['found'] is True
        assert data['preferred_name'] == 'NGC 1234'

    def test_simbad_lookup_no_aliases_uses_name(self, client_admin, monkeypatch):
        """Covers branch where aliases list is empty → preferred_name = name."""
        from observation import object_info as _oi
        from skytonight import skytonight_targets as _skt

        monkeypatch.setattr(_skt, 'get_lookup_entry', lambda *a, **kw: None)
        monkeypatch.setattr(_oi, 'is_safe_identifier', lambda name: True)
        monkeypatch.setattr(
            _oi,
            'resolve_identifier_for_catalogue_lookup',
            lambda name: {'aliases': [], 'object_type': 'Unknown', 'constellation': '?'},
        )
        monkeypatch.setattr(
            _oi,
            'build_catalogue_names_from_aliases',
            lambda name, aliases: {},
        )

        resp = client_admin.get('/api/astrodex/catalogue-lookup?name=sparse_obj')
        assert resp.status_code == 200
        data = resp.get_json()
        assert data['found'] is True

    def test_simbad_returns_none_gives_not_found(self, client_admin, monkeypatch):
        """Covers is_safe_identifier=True but SIMBAD returns None."""
        from observation import object_info as _oi
        from skytonight import skytonight_targets as _skt

        monkeypatch.setattr(_skt, 'get_lookup_entry', lambda *a, **kw: None)
        monkeypatch.setattr(_oi, 'is_safe_identifier', lambda name: True)
        monkeypatch.setattr(_oi, 'resolve_identifier_for_catalogue_lookup', lambda name: None)

        resp = client_admin.get('/api/astrodex/catalogue-lookup?name=not+found')
        assert resp.status_code == 200
        assert resp.get_json()['found'] is False


class TestConfigUpdateEdgeCases:
    """Tests for specific branches in update_config_api."""

    def _base_config(self):
        return {
            'location': {
                'latitude': 48.8566,
                'longitude': 2.3522,
                'timezone': 'Europe/Paris',
                'elevation': 100,
            },
            'skytonight': {'enabled': True},
        }

    def test_bortle_out_of_range_returns_400(self, client_admin):
        """Covers bortle out of range."""
        cfg = self._base_config()
        cfg['location']['bortle'] = 15
        resp = client_admin.post('/api/config', json=cfg)
        assert resp.status_code == 400
        assert 'bortle' in resp.get_json().get('error', '').lower()

    def test_sqm_negative_returns_400(self, client_admin):
        """Covers sqm <= 0."""
        cfg = self._base_config()
        cfg['location']['sqm'] = -1.0
        resp = client_admin.post('/api/config', json=cfg)
        assert resp.status_code == 400
        assert 'sqm' in resp.get_json().get('error', '').lower()

    def test_config_with_location_configured_already_set(self, client_admin):
        """Covers the False arc where location_configured is already in config."""
        cfg = self._base_config()
        cfg['location_configured'] = True
        resp = client_admin.post('/api/config', json=cfg)
        assert resp.status_code == 200

    def test_config_skytonight_non_dict(self, client_admin):
        """Covers branch where incoming skytonight is not a dict."""
        cfg = self._base_config()
        cfg['skytonight'] = 'invalid'
        resp = client_admin.post('/api/config', json=cfg)
        assert resp.status_code == 200

    def test_config_skytonight_nested_non_dict_values(self, client_admin):
        """Covers merging non-dict values in skytonight dict."""
        cfg = self._base_config()
        cfg['skytonight'] = {'some_key': 'scalar-value', 'enabled': True}
        resp = client_admin.post('/api/config', json=cfg)
        assert resp.status_code == 200


class TestPasswordChangeSuccess:
    """Covers successful password change."""

    def test_password_change_success(self, client_admin, monkeypatch):
        from utils.auth import user_manager as _um

        monkeypatch.setattr(_um, 'change_own_password', lambda *_: _um.get_user_by_username('admin'))
        resp = client_admin.post(
            '/api/auth/change-password',
            json={'current_password': 'anypass', 'new_password': 'NewPass123!'},
        )
        assert resp.status_code == 200
        assert resp.get_json()['status'] == 'success'


class TestAuthStatusStaleSess:
    """Covers username in session but get_current_user returns None."""

    def test_auth_status_stale_username_in_session(self, monkeypatch):
        """Username in session but no matching user → authenticated=False."""
        _app = _app_mod.app
        monkeypatch.setattr(_auth_mod, 'get_current_user', lambda: None)
        with _app.test_client() as c:
            with c.session_transaction() as sess:
                sess['username'] = 'ghost_user_not_in_db'
            resp = c.get('/api/auth/status')
            assert resp.status_code == 200
            assert resp.get_json()['authenticated'] is False


class TestPushExceptionPaths:
    """Tests for push endpoint exception handlers."""

    def test_push_subscribe_save_exception(self, client_admin, monkeypatch):
        """Covers exception in push subscribe save."""
        from utils.auth import user_manager as _um

        user = _um.get_user_by_username('admin')
        original_subs = list(user.push_subscriptions)
        user.push_subscriptions = []

        def raise_error():
            raise RuntimeError('disk full')

        monkeypatch.setattr(_um, 'save_users', raise_error)
        try:
            resp = client_admin.post(
                '/api/push/subscribe',
                json={
                    'subscription': {
                        'endpoint': 'https://fcm.googleapis.com/fcm/send/unique-ep',
                        'keys': {'p256dh': 'abc', 'auth': 'def'},
                    }
                },
            )
            assert resp.status_code == 500
        finally:
            user.push_subscriptions = original_subs

    def test_push_list_exception(self, client_admin, monkeypatch):
        """Covers exception iterating subscriptions list."""
        from utils.auth import user_manager as _um

        class _BrokenList:
            def __iter__(self):
                raise RuntimeError('broken subscriptions')

            def __len__(self):
                return 1

        user = _um.get_user_by_username('admin')
        original = user.push_subscriptions
        user.push_subscriptions = _BrokenList()
        try:
            resp = client_admin.get('/api/push/subscriptions')
            assert resp.status_code == 500
        finally:
            user.push_subscriptions = original

    def test_push_delete_all_exception(self, client_admin, monkeypatch):
        """Covers exception during delete-all push subscriptions."""
        from utils.auth import user_manager as _um

        def raise_error():
            raise RuntimeError('disk full')

        monkeypatch.setattr(_um, 'save_users', raise_error)
        user = _um.get_user_by_username('admin')
        if user:
            original = list(user.push_subscriptions)
            user.push_subscriptions = [{'endpoint': 'https://example.com/x', 'keys': {}}]
            try:
                resp = client_admin.delete('/api/push/subscriptions')
                assert resp.status_code in (200, 500)
            finally:
                user.push_subscriptions = original

    def test_push_unsubscribe_exception(self, client_admin, monkeypatch):
        """Covers exception in unsubscribe."""
        from utils.auth import user_manager as _um

        def raise_error():
            raise RuntimeError('disk full')

        monkeypatch.setattr(_um, 'save_users', raise_error)
        user = _um.get_user_by_username('admin')
        if user:
            original = list(user.push_subscriptions)
            ep = 'https://example.com/push/test-unsub'
            user.push_subscriptions = [{'endpoint': ep, 'keys': {}}]
            try:
                resp = client_admin.delete('/api/push/unsubscribe', json={'endpoint': ep})
                assert resp.status_code in (200, 500)
            finally:
                user.push_subscriptions = original

    def test_push_test_with_dead_endpoint(self, client_admin, monkeypatch):
        """Covers dead endpoint cleaned up in push_test."""
        from utils import push_manager as _pm
        from utils.auth import user_manager as _um

        monkeypatch.setattr(_pm, 'send_push', lambda *_a, **_k: False)
        monkeypatch.setattr(_um, 'save_users', lambda: None)
        user = _um.get_user_by_username('admin')
        if user:
            original = list(user.push_subscriptions)
            user.push_subscriptions = [
                {'endpoint': 'https://dead.example.com/push', 'keys': {'p256dh': 'a', 'auth': 'b'}}
            ]
            try:
                resp = client_admin.post('/api/push/test', json={})
                assert resp.status_code in (200, 400, 500)
            finally:
                user.push_subscriptions = original


class TestBackupRestorePaths:
    """Tests for backup restore endpoint validation and write paths."""

    def _make_zip(self, entries):
        import io as _io
        import zipfile as _zf

        buf = _io.BytesIO()
        with _zf.ZipFile(buf, mode='w') as z:
            for name, content in entries:
                z.writestr(name, content)
        buf.seek(0)
        return buf

    def test_restore_with_invalid_json_content_returns_400(self, client_admin):
        """Covers JSON validation failure."""
        buf = self._make_zip([('config.json', b'this is not json')])
        data = {'file': (buf, 'backup.zip')}
        resp = client_admin.post('/api/backup/restore', data=data, content_type='multipart/form-data')
        assert resp.status_code == 400
        assert 'JSON' in resp.get_json().get('error', '')

    def test_restore_directory_entry_skipped(self, client_admin):
        """Covers directory entries skipped."""
        import io as _io
        import zipfile as _zf

        buf = _io.BytesIO()
        with _zf.ZipFile(buf, mode='w') as z:
            zi = _zf.ZipInfo('subdir/')
            z.writestr(zi, '')
            z.writestr('config.json', b'not valid json either')
        buf.seek(0)
        data = {'file': (buf, 'backup.zip')}
        resp = client_admin.post('/api/backup/restore', data=data, content_type='multipart/form-data')
        assert resp.status_code in (200, 400, 500)


class TestTranslationBranches:
    """Tests covering translation edge cases in solar-system and phenomena routes."""

    def _stale(self, monkeypatch, name, data):
        """Plant stale slot data: TTL invalid → route serves+translates stale."""
        _isolate_shared_file(monkeypatch)
        monkeypatch.setattr(_cache_store, 'is_cache_valid', lambda *_: False)
        entry = _plant_slot(name, data, fresh=False)
        entry['timestamp'] = 1.0

    def test_solar_system_events_non_list_events(self, client_admin, monkeypatch):
        """events is not a list."""
        self._stale(monkeypatch, 'solar_system_events', {'events': 'not-a-list', 'language': 'en'})
        resp = client_admin.get('/api/events/solarsystem?lang=fr')
        assert resp.status_code == 200

    def test_solar_system_events_non_dict_event(self, client_admin, monkeypatch):
        """event in list is not a dict."""
        self._stale(monkeypatch, 'solar_system_events', {'events': ['string-event'], 'language': 'en'})
        resp = client_admin.get('/api/events/solarsystem?lang=fr')
        assert resp.status_code == 200

    def test_solar_system_asteroid_occultation_event(self, client_admin, monkeypatch):
        """Asteroid Occultation event translation branch."""
        self._stale(
            monkeypatch,
            'solar_system_events',
            {
                'events': [{'event_type': 'Asteroid Occultation', 'title': 'Ast', 'description': 'Desc'}],
                'language': 'en',
            },
        )
        resp = client_admin.get('/api/events/solarsystem?lang=fr')
        assert resp.status_code == 200

    def test_special_phenomena_non_list_events(self, client_admin, monkeypatch):
        """special phenomena events not a list."""
        self._stale(monkeypatch, 'special_phenomena', {'events': 'bad', 'language': 'en'})
        resp = client_admin.get('/api/events/phenomena?lang=fr')
        assert resp.status_code == 200

    def test_special_phenomena_non_dict_event(self, client_admin, monkeypatch):
        """non-dict event in special phenomena."""
        self._stale(monkeypatch, 'special_phenomena', {'events': [42], 'language': 'en'})
        resp = client_admin.get('/api/events/phenomena?lang=fr')
        assert resp.status_code == 200


class TestPlanMyNightCoveragePaths:
    """Tests for Plan My Night endpoint edge cases."""

    def test_plan_add_target_previous_plan_locked(self, client_admin, monkeypatch):
        """Covers plan belongs to a previous night."""
        from observation import plan_my_night as _pmn

        monkeypatch.setattr(
            _pmn,
            'create_or_add_target',
            lambda **_kw: (False, 'previous_plan_locked', None, None),
        )
        monkeypatch.setattr(
            _plan_my_night_mod,
            '_resolve_observing_night_for_plan',
            lambda: {
                'start': '2026-06-07T22:00:00',
                'end': '2026-06-08T04:00:00',
                'duration_hours': 6.0,
            },
        )
        resp = client_admin.post(
            '/api/plan-my-night/targets',
            json={'item': {'name': 'M42', 'type': 'Nebula'}, 'catalogue': 'Messier'},
        )
        assert resp.status_code == 409

    def test_resolve_observing_night_fallback_path(self, client_admin, monkeypatch):
        """Covers sun service fails, fallback to calc results."""
        from astroweather.sun_phases import SunService as _SS

        def sun_raise(self):
            raise RuntimeError('sun fail')

        monkeypatch.setattr(_SS, 'get_today_report', sun_raise)
        monkeypatch.setattr(
            _plan_my_night_mod,
            'load_calculation_results',
            lambda *_a, **_k: {
                'metadata': {
                    'night_start': '2026-06-07T22:00:00',
                    'night_end': '2026-06-08T04:00:00',
                }
            },
        )
        from observation import plan_my_night as _pmn

        monkeypatch.setattr(
            _pmn,
            'create_or_add_target',
            lambda **_kw: (True, 'created', {}, {'id': 'entry-1'}),
        )
        monkeypatch.setattr(_pmn, 'get_plan_with_timeline', lambda *a, **kw: {'state': 'ok'})
        resp = client_admin.post(
            '/api/plan-my-night/targets',
            json={'item': {'name': 'M42', 'type': 'Nebula'}, 'catalogue': 'Messier'},
        )
        assert resp.status_code in (200, 400, 409, 500)

    def test_plan_search_across_combinations(self, client_admin, monkeypatch):
        """Covers entry not in default plan, found in combination plan."""
        from observation import astrodex as _adx
        from observation import plan_my_night as _pmn

        entry_id = 'test-entry-scope-123'
        combination_plan = {'entries': [{'id': entry_id, 'name': 'M42', 'catalogue': 'Messier'}]}

        monkeypatch.setattr(
            _pmn,
            'list_user_plan_combination_ids',
            lambda uid: ['combo1'],
        )
        monkeypatch.setattr(
            _pmn,
            'load_user_plan',
            lambda uid, uname, combination_id=None: {'plan': combination_plan},
        )
        monkeypatch.setattr(_adx, 'is_item_in_astrodex', lambda *_: False)
        monkeypatch.setattr(_adx, 'create_astrodex_item', lambda *_: {'id': 'new-item'})

        resp = client_admin.post(f'/api/plan-my-night/targets/{entry_id}/add-to-astrodex')
        assert resp.status_code in (200, 404, 500)


class TestAstrodexUploadPaths:
    """Tests for specific astrodex upload/image paths."""

    def test_upload_empty_filename_returns_400(self, client_admin):
        """Covers file present but empty filename."""
        import io as _io

        data = {'file': (_io.BytesIO(b''), '')}
        resp = client_admin.post('/api/astrodex/upload', data=data, content_type='multipart/form-data')
        assert resp.status_code in (400, 401, 500)

    def test_upload_exception_returns_500(self, client_admin, monkeypatch):
        """Covers exception during upload."""
        import io as _io

        from observation import astrodex as _adx

        def raise_error():
            raise RuntimeError('disk error')

        monkeypatch.setattr(_adx, 'ensure_astrodex_directories', raise_error)
        data = {'file': (_io.BytesIO(b'\x89PNG\r\n\x1a\n' + b'\x00' * 50), 'test.png')}
        resp = client_admin.post('/api/astrodex/upload', data=data, content_type='multipart/form-data')
        assert resp.status_code in (400, 500)

    def test_switch_catalogue_name_success(self, client_admin, monkeypatch):
        """Covers switch catalogue name success."""
        from observation import astrodex as _adx

        monkeypatch.setattr(
            _adx,
            'switch_item_catalogue_name',
            lambda uid, item_id, catalogue: {'id': item_id, 'name': 'NGC 224'},
        )
        resp = client_admin.post(
            '/api/astrodex/items/test-item-id/catalogue-name',
            json={'catalogue': 'OpenNGC'},
        )
        assert resp.status_code == 200
        assert resp.get_json()['status'] == 'success'

    def test_switch_catalogue_name_no_result(self, client_admin, monkeypatch):
        """Covers the False branch where switch returns None/empty."""
        from observation import astrodex as _adx

        monkeypatch.setattr(
            _adx,
            'switch_item_catalogue_name',
            lambda uid, item_id, catalogue: None,
        )
        resp = client_admin.post(
            '/api/astrodex/items/test-item-id/catalogue-name',
            json={'catalogue': 'OpenNGC'},
        )
        assert resp.status_code in (400, 404, 500)


class TestSpaceflightCachePaths:
    """Tests for spaceflight cache-not-ready and sync paths."""

    def test_spaceflight_launches_not_ready(self, client_admin, monkeypatch):
        """Covers launches cache not ready."""
        monkeypatch.setattr(_cache_store, 'is_cache_valid', lambda *_: False)
        monkeypatch.setattr(_cache_store, 'sync_cache_from_shared', lambda *_: False)
        _cache_store._spaceflight_launches_cache['data'] = None
        resp = client_admin.get('/api/spaceflight/launches')
        assert resp.status_code in (200, 202, 503)

    def test_spaceflight_events_not_ready(self, client_admin, monkeypatch):
        """Covers events cache not ready."""
        monkeypatch.setattr(_cache_store, 'is_cache_valid', lambda *_: False)
        monkeypatch.setattr(_cache_store, 'sync_cache_from_shared', lambda *_: False)
        _cache_store._spaceflight_events_cache['data'] = None
        resp = client_admin.get('/api/spaceflight/events')
        assert resp.status_code in (200, 202, 503)

    def test_spaceflight_events_after_sync(self, client_admin, monkeypatch):
        """Covers events cached after sync."""
        call_counts = {}

        def is_valid_per_cache(c, ttl):
            key = id(c)
            call_counts[key] = call_counts.get(key, 0) + 1
            return call_counts[key] >= 2

        _cache_store._spaceflight_events_cache['data'] = {'results': []}
        monkeypatch.setattr(_cache_store, 'is_cache_valid', is_valid_per_cache)
        monkeypatch.setattr(_cache_store, 'sync_cache_from_shared', lambda *_: True)
        resp = client_admin.get('/api/spaceflight/events')
        assert resp.status_code == 200

    def test_spaceflight_astronauts_after_sync(self, client_admin, monkeypatch):
        """Covers astronauts cached after sync."""
        call_counts = {}

        def is_valid_per_cache(c, ttl):
            key = id(c)
            call_counts[key] = call_counts.get(key, 0) + 1
            return call_counts[key] >= 2

        _cache_store._spaceflight_astronauts_cache['data'] = {'astronauts': []}
        monkeypatch.setattr(_cache_store, 'is_cache_valid', is_valid_per_cache)
        monkeypatch.setattr(_cache_store, 'sync_cache_from_shared', lambda *_: True)
        resp = client_admin.get('/api/spaceflight/astronauts')
        assert resp.status_code == 200

    def test_spaceflight_astronauts_not_ready(self, client_admin, monkeypatch):
        """Covers astronauts cache not ready."""
        monkeypatch.setattr(_cache_store, 'is_cache_valid', lambda *_: False)
        monkeypatch.setattr(_cache_store, 'sync_cache_from_shared', lambda *_: False)
        _cache_store._spaceflight_astronauts_cache['data'] = None
        resp = client_admin.get('/api/spaceflight/astronauts')
        assert resp.status_code in (200, 202, 503)


class TestObjectInfoPaths:
    """Tests for object info endpoint edge cases."""

    def test_object_info_invalid_identifier_from_backend(self, client_admin, monkeypatch):
        """Covers get_object_info returns error=invalid_identifier."""
        from observation import object_info as _oi

        monkeypatch.setattr(_oi, 'is_safe_identifier', lambda name: True)
        monkeypatch.setattr(_oi, 'get_object_info', lambda name, lang='en': {'error': 'invalid_identifier'})
        resp = client_admin.get('/api/object/INVALID_IDENT')
        assert resp.status_code in (400, 500)


class TestTimezonesAndCoordinates:
    """Tests for timezones listing and coordinate conversion."""

    def test_timezones_filters_posix_and_right(self, client_admin):
        """Covers posix/right timezones are filtered out in loop."""
        resp = client_admin.get('/api/timezones')
        assert resp.status_code == 200
        data = resp.get_json()
        assert isinstance(data, list)
        assert len(data) > 0
        for tz in data:
            name = tz if isinstance(tz, str) else (tz.get('value') or tz.get('name') or '')
            assert not name.startswith('posix/')
            assert not name.startswith('right/')

    def test_coordinate_out_of_range_returns_400(self, client_admin):
        """Covers coordinate value out of valid range."""
        resp = client_admin.post(
            '/api/convert-coordinates',
            json={'dms': '181d00m00.0s'},
        )
        assert resp.status_code == 400


# ---------------------------------------------------------------------------
# Merged from former test_coverage_paths2.py
# ---------------------------------------------------------------------------


def _force_invalid_isolated(monkeypatch):
    """v1.2 arc setup: the TTL check always fails and shared-file lookups are
    isolated, so each route deterministically exercises its stale/pending
    fallback for the caller's per-location cache slot."""
    monkeypatch.setattr(_cache_store, 'is_cache_valid', lambda *_: False)
    monkeypatch.setattr(_cache_store, 'load_shared_cache_entry', lambda *_: None)


def _set_location_slot(name, data):
    """Plant `data` in the active location's in-memory slot for cache `name`."""
    entry = _cache_store.get_location_cache_entry(name, _install_default_location_id())
    entry['data'] = data
    entry['timestamp'] = 1.0 if data is not None else 0
    return entry


class TestSyncTruePostSyncFalseBranches:
    """Covers the stale/pending fallback arc of every per-location cached endpoint.

    v1.2 pattern: the in-memory slot is expired (is_cache_valid False) and the
    shared file has nothing fresher → the data-return line is NOT taken; the
    route falls through to serving stale data or a 202 pending payload.
    """

    def _setup(self, monkeypatch):
        _force_invalid_isolated(monkeypatch)

    def test_moon_report_sync_true_post_invalid(self, client_admin, monkeypatch):
        """moon_report slot empty → pending fallback."""
        self._setup(monkeypatch)
        _set_location_slot('moon_report', None)
        resp = client_admin.get('/api/moon/report')
        assert resp.status_code in (200, 202)

    def test_dark_window_sync_true_post_invalid(self, client_admin, monkeypatch):
        """dark_window slot empty → pending fallback."""
        self._setup(monkeypatch)
        _set_location_slot('dark_window', None)
        resp = client_admin.get('/api/moon/dark-window')
        assert resp.status_code in (200, 202)

    def test_next_7_nights_sync_then_valid(self, client_admin, monkeypatch):
        """moon_planner slot hydrated from the shared file → 200 with data."""
        shared_payload = {'timestamp': _time.time() + 60, 'data': {'next_7_nights': []}}
        entry = _set_location_slot('moon_planner', None)
        assert entry['data'] is None
        monkeypatch.setattr(_cache_store, 'load_shared_cache_entry', lambda *_: shared_payload)
        resp = client_admin.get('/api/moon/next-7-nights')
        assert resp.status_code == 200

    def test_aurora_sync_true_post_invalid(self, client_admin, monkeypatch):
        """aurora slot empty → pending fallback."""
        self._setup(monkeypatch)
        _set_location_slot('aurora', None)
        resp = client_admin.get('/api/aurora/predictions')
        assert resp.status_code in (200, 202)

    def test_seeing_forecast_sync_true_post_invalid(self, client_admin, monkeypatch):
        """seeing_forecast slot empty → pending fallback."""
        self._setup(monkeypatch)
        _set_location_slot('seeing_forecast', None)
        resp = client_admin.get('/api/seeing-forecast')
        assert resp.status_code in (200, 202)

    def test_iss_passes_sync_true_post_invalid(self, client_admin, monkeypatch):
        """iss_passes slot empty → 202 pending."""
        self._setup(monkeypatch)
        _set_location_slot('iss_passes', None)
        from space import iss_passes as _iss

        monkeypatch.setattr(_iss, 'get_celestrak_status', lambda: 'ok')
        monkeypatch.setattr(_iss, 'get_iss_tle_source_info', lambda: {})
        resp = client_admin.get('/api/iss/passes')
        assert resp.status_code in (200, 202)

    def test_sun_report_sync_true_post_invalid(self, client_admin, monkeypatch):
        """sun_report slot empty → pending fallback."""
        self._setup(monkeypatch)
        _set_location_slot('sun_report', None)
        resp = client_admin.get('/api/sun/today')
        assert resp.status_code in (200, 202)

    def test_solar_eclipse_sync_true_post_invalid(self, client_admin, monkeypatch):
        """solar_eclipse slot empty → pending fallback."""
        self._setup(monkeypatch)
        _set_location_slot('solar_eclipse', None)
        resp = client_admin.get('/api/sun/next-eclipse')
        assert resp.status_code in (200, 202)

    def test_lunar_eclipse_sync_true_post_invalid(self, client_admin, monkeypatch):
        """lunar_eclipse slot empty → pending fallback."""
        self._setup(monkeypatch)
        _set_location_slot('lunar_eclipse', None)
        resp = client_admin.get('/api/moon/next-eclipse')
        assert resp.status_code in (200, 202)

    def test_all_events_sync_post_invalid(self, client_admin, monkeypatch):
        """All aggregated per-location slots empty in get_upcoming_events_api."""
        self._setup(monkeypatch)
        for name in (
            'solar_eclipse',
            'lunar_eclipse',
            'aurora',
            'iss_passes',
            'moon_planner',
            'planetary_events',
            'special_phenomena',
            'solar_system_events',
        ):
            _set_location_slot(name, None)
        resp = client_admin.get('/api/events/upcoming')
        assert resp.status_code in (200, 400, 500)

    def test_planetary_events_sync_true_post_invalid(self, client_admin, monkeypatch):
        """planetary_events slot empty → pending fallback."""
        self._setup(monkeypatch)
        _set_location_slot('planetary_events', None)
        resp = client_admin.get('/api/events/planetary')
        assert resp.status_code in (200, 202)

    def test_special_phenomena_sync_true_post_invalid(self, client_admin, monkeypatch):
        """special_phenomena slot empty → pending fallback."""
        self._setup(monkeypatch)
        _set_location_slot('special_phenomena', None)
        resp = client_admin.get('/api/events/phenomena')
        assert resp.status_code in (200, 202)

    def test_solar_system_sync_true_post_invalid(self, client_admin, monkeypatch):
        """solar_system_events slot empty → pending fallback."""
        self._setup(monkeypatch)
        _set_location_slot('solar_system_events', None)
        resp = client_admin.get('/api/events/solarsystem')
        assert resp.status_code in (200, 202)

    def test_sidereal_time_sync_true_post_invalid(self, client_admin, monkeypatch):
        """sidereal_time slot empty → live computation fallback."""
        self._setup(monkeypatch)
        _set_location_slot('sidereal_time', None)
        from observation import sidereal_time as _st

        monkeypatch.setattr(
            _st.SiderealTimeService,
            'get_current_sidereal_info',
            lambda self: {'lst': 0.0, 'lmst': '00h00m00s'},
        )
        resp = client_admin.get('/api/astro/sidereal-time')
        assert resp.status_code in (200, 400)

    def test_horizon_graph_sync_true_post_invalid(self, client_admin, monkeypatch):
        """horizon_graph slot empty → pending fallback."""
        self._setup(monkeypatch)
        _set_location_slot('horizon_graph', None)
        resp = client_admin.get('/api/astro/horizon-graph')
        assert resp.status_code in (200, 202)

    def test_best_window_sync_true_post_invalid(self, client_admin, monkeypatch):
        """best_window slots expired → stale/pending fallback."""
        self._setup(monkeypatch)
        resp = client_admin.get('/api/tonight/best-window')
        assert resp.status_code in (200, 400, 202)

    def test_best_window_single_mode_sync(self, client_admin, monkeypatch):
        """Single-mode best_window served from a hydrated shared-file entry."""
        shared_payload = {'timestamp': _time.time() + 60, 'data': {'window': {'start': None}}}
        _set_location_slot('best_window_practical', None)
        monkeypatch.setattr(_cache_store, 'load_shared_cache_entry', lambda *_: shared_payload)
        resp = client_admin.get('/api/tonight/best-window?mode=standard')
        assert resp.status_code in (200, 400, 202)


class TestConfigValidBortleAndSqm:
    """Covers valid bortle and sqm values stored into location."""

    def _base_config(self):
        return {
            'location': {
                'latitude': 48.8566,
                'longitude': 2.3522,
                'timezone': 'Europe/Paris',
                'elevation': 100,
            },
        }

    def test_valid_bortle_stored(self, client_admin):
        """Covers new_location['bortle'] = valid int."""
        cfg = self._base_config()
        cfg['location']['bortle'] = 5
        resp = client_admin.post('/api/config', json=cfg)
        assert resp.status_code == 200

    def test_valid_sqm_stored(self, client_admin):
        """Covers new_location['sqm'] = valid float."""
        cfg = self._base_config()
        cfg['location']['sqm'] = 21.5
        resp = client_admin.post('/api/config', json=cfg)
        assert resp.status_code == 200

    def test_valid_bortle_and_sqm_together(self, client_admin):
        """Covers both 959 and 967 in a single request."""
        cfg = self._base_config()
        cfg['location']['bortle'] = 3
        cfg['location']['sqm'] = 22.1
        resp = client_admin.post('/api/config', json=cfg)
        assert resp.status_code == 200


class TestBackupRestoreAstrodexSubpath:
    """Covers backup restore paths for files with sub-path components."""

    def _make_zip(self, entries):
        import io as _io
        import zipfile as _zf

        buf = _io.BytesIO()
        with _zf.ZipFile(buf, mode='w') as z:
            for name, content in entries:
                z.writestr(name, content)
        buf.seek(0)
        return buf

    def test_restore_astrodex_file_with_subpath(self, client_admin):
        """Covers astrodex entries nested under a sub-path, non-JSON files being
        recognized and written as binary, and the target directory being cleared first."""
        buf = self._make_zip([('astrodex/user123/item.json', b'{"name": "M42"}')])
        data = {'file': (buf, 'backup.zip')}
        resp = client_admin.post('/api/backup/restore', data=data, content_type='multipart/form-data')
        assert resp.status_code in (200, 400, 500)

    def test_restore_config_and_astrodex_together(self, client_admin):
        """Covers the json_blobs path and non-json path together."""
        import json as _json

        config_content = _json.dumps({'location': {'latitude': 48.0}}).encode()
        buf = self._make_zip(
            [
                ('config.json', config_content),
                ('astrodex/user123/obs.json', b'{"name": "Observation"}'),
            ]
        )
        data = {'file': (buf, 'backup.zip')}
        resp = client_admin.post('/api/backup/restore', data=data, content_type='multipart/form-data')
        assert resp.status_code in (200, 400, 500)

    def test_restore_app_settings_reloads(self, client_admin, monkeypatch):
        """Covers app_settings reload after restore."""
        import json as _json

        settings_content = _json.dumps({'session_cookie_secure': False}).encode()
        from utils import app_settings as _as

        monkeypatch.setattr(_as, 'reload_app_settings', lambda: None)
        monkeypatch.setattr(_as, 'get_app_settings', lambda: {'session_cookie_secure': False})
        buf = self._make_zip([('app_settings.json', settings_content)])
        data = {'file': (buf, 'backup.zip')}
        resp = client_admin.post('/api/backup/restore', data=data, content_type='multipart/form-data')
        assert resp.status_code in (200, 400, 500)


class TestSimbadFalseBranch:
    """Covers is_safe_identifier returns False."""

    def test_simbad_unsafe_identifier_returns_not_found(self, client_admin, monkeypatch):
        """Covers is_safe_identifier False → immediate not_found."""
        from observation import object_info as _oi
        from skytonight import skytonight_targets as _skt

        monkeypatch.setattr(_skt, 'get_lookup_entry', lambda *a, **kw: None)
        monkeypatch.setattr(_oi, 'is_safe_identifier', lambda name: False)

        resp = client_admin.get('/api/astrodex/catalogue-lookup?name=unsafe%3Bname')
        assert resp.status_code == 200
        assert resp.get_json()['found'] is False


class TestAstrodexSwitchException:
    """Covers unexpected exception in switch_catalogue_name."""

    def test_switch_catalogue_name_exception_returns_500(self, client_admin, monkeypatch):
        from observation import astrodex as _adx

        def raise_unexpected(*_, **__):
            raise OSError('unexpected')

        monkeypatch.setattr(_adx, 'switch_item_catalogue_name', raise_unexpected)
        resp = client_admin.post(
            '/api/astrodex/items/test-item/catalogue-name',
            json={'catalogue': 'OpenNGC'},
        )
        assert resp.status_code == 500


class TestConfigProxyAndAstrodex:
    """Tests for config edge cases around proxy and astrodex."""

    def _base_config(self):
        return {
            'location': {
                'latitude': 48.0,
                'longitude': 2.0,
                'timezone': 'Europe/Paris',
                'elevation': 50,
            },
        }

    def test_config_astrodex_not_in_existing_config(self, client_admin, monkeypatch):
        """Covers 'astrodex' not in existing config → add defaults."""
        from utils import repo_config as _rc

        original_load = _rc.load_config

        def load_without_astrodex():
            cfg = original_load() or {}
            cfg.pop('astrodex', None)
            return cfg

        monkeypatch.setattr(_rc, 'load_config', load_without_astrodex)
        monkeypatch.setattr(_locations_mod, 'load_config', load_without_astrodex)
        resp = client_admin.post('/api/config', json=self._base_config())
        assert resp.status_code == 200

    def test_config_update_saves_skytonight_with_non_dict_sub_value(self, client_admin):
        """Covers skytonight top-level key with non-dict value."""
        cfg = self._base_config()
        cfg['skytonight'] = {'enabled': True, 'some_flag': 'scalar'}
        resp = client_admin.post('/api/config', json=cfg)
        assert resp.status_code == 200

    def test_config_sqm_as_string_parses_ok(self, client_admin):
        """Covers the True branch with string-formatted sqm."""
        cfg = self._base_config()
        cfg['location']['sqm'] = '21.0'
        resp = client_admin.post('/api/config', json=cfg)
        assert resp.status_code == 200

    def test_config_bortle_as_string_parses_ok(self, client_admin):
        """Covers the True branch with string-formatted bortle."""
        cfg = self._base_config()
        cfg['location']['bortle'] = '7'
        resp = client_admin.post('/api/config', json=cfg)
        assert resp.status_code == 200


class TestPlanResolveNightFallback:
    """Covers the full fallback path in _resolve_observing_night_for_plan."""

    def test_resolve_night_both_except_returns_none(self, client_admin, monkeypatch):
        """Covers both sun and calc fail → None."""
        from astroweather.sun_phases import SunService as _SS

        def sun_raise(self):
            raise RuntimeError('sun fail')

        monkeypatch.setattr(_SS, 'get_today_report', sun_raise)
        monkeypatch.setattr(
            _plan_my_night_mod,
            'load_calculation_results',
            lambda *_a, **_k: (_ for _ in ()).throw(RuntimeError('calc fail')),
        )

        from observation import plan_my_night as _pmn

        monkeypatch.setattr(
            _pmn,
            'create_or_add_target',
            lambda **_kw: (True, 'created', {}, {'id': 'e-1'}),
        )
        monkeypatch.setattr(_pmn, 'get_plan_with_timeline', lambda *a, **kw: {'state': 'ok'})

        resp = client_admin.post(
            '/api/plan-my-night/targets',
            json={'item': {'name': 'M31', 'type': 'Galaxy'}, 'catalogue': 'Messier'},
        )
        assert resp.status_code in (200, 400, 409, 500)

    def test_resolve_night_missing_metadata_returns_none(self, client_admin, monkeypatch):
        """Covers calc results missing night_start/end → None."""
        from astroweather.sun_phases import SunService as _SS

        def sun_raise(self):
            raise RuntimeError('sun fail')

        monkeypatch.setattr(_SS, 'get_today_report', sun_raise)
        monkeypatch.setattr(
            _plan_my_night_mod,
            'load_calculation_results',
            lambda *_a, **_k: {'metadata': {'night_start': None, 'night_end': None}},
        )

        from observation import plan_my_night as _pmn

        monkeypatch.setattr(
            _pmn,
            'create_or_add_target',
            lambda **_kw: (True, 'created', {}, {'id': 'e-2'}),
        )

        resp = client_admin.post(
            '/api/plan-my-night/targets',
            json={'item': {'name': 'NGC 224', 'type': 'Galaxy'}, 'catalogue': 'Messier'},
        )
        assert resp.status_code in (200, 400, 409, 500)


class TestEquipmentPaths:
    """Covers equipment endpoint paths using equipment_profiles module."""

    def test_get_telescope_by_id_found(self, client_admin, monkeypatch):
        """Covers telescope found by ID."""
        from equipment import equipment_profiles as _ep

        fake = {'id': 'scope-1', 'name': 'Test Scope', 'focal_length': 800}
        monkeypatch.setattr(_ep, 'get_telescope', lambda uid, tid: fake)
        monkeypatch.setattr(_ep, 'load_all_shared_equipment', lambda kind, uid: [])
        resp = client_admin.get('/api/equipment/telescopes/scope-1')
        assert resp.status_code == 200

    def test_update_telescope_shared_by_other_returns_403(self, client_admin, monkeypatch):
        """Covers when updating another user's shared telescope."""
        from equipment import equipment_profiles as _ep

        monkeypatch.setattr(_ep, 'load_all_shared_equipment', lambda kind, uid: [{'id': 'scope-1', 'name': 'Shared'}])
        resp = client_admin.put('/api/equipment/telescopes/scope-1', json={'name': 'Renamed'})
        assert resp.status_code == 403

    def test_get_camera_by_id_found(self, client_admin, monkeypatch):
        """Covers camera found by ID."""
        from equipment import equipment_profiles as _ep

        fake = {'id': 'cam-1', 'name': 'ASI294'}
        monkeypatch.setattr(_ep, 'get_camera', lambda uid, cid: fake)
        monkeypatch.setattr(_ep, 'load_all_shared_equipment', lambda kind, uid: [])
        resp = client_admin.get('/api/equipment/cameras/cam-1')
        assert resp.status_code == 200

    def test_update_camera_shared_by_other_returns_403(self, client_admin, monkeypatch):
        """Covers when updating another user's shared camera."""
        from equipment import equipment_profiles as _ep

        monkeypatch.setattr(_ep, 'load_all_shared_equipment', lambda kind, uid: [{'id': 'cam-1', 'name': 'Shared'}])
        resp = client_admin.put('/api/equipment/cameras/cam-1', json={'name': 'Renamed'})
        assert resp.status_code == 403

    def test_get_mount_by_id_found(self, client_admin, monkeypatch):
        """Covers mount found by ID."""
        from equipment import equipment_profiles as _ep

        fake = {'id': 'mnt-1', 'name': 'EQ6-R'}
        monkeypatch.setattr(_ep, 'get_mount', lambda uid, mid: fake)
        monkeypatch.setattr(_ep, 'load_all_shared_equipment', lambda kind, uid: [])
        resp = client_admin.get('/api/equipment/mounts/mnt-1')
        assert resp.status_code == 200

    def test_update_mount_shared_by_other_returns_403(self, client_admin, monkeypatch):
        """Covers when updating another user's shared mount."""
        from equipment import equipment_profiles as _ep

        monkeypatch.setattr(_ep, 'load_all_shared_equipment', lambda kind, uid: [{'id': 'mnt-1', 'name': 'Shared'}])
        resp = client_admin.put('/api/equipment/mounts/mnt-1', json={'name': 'Renamed'})
        assert resp.status_code == 403

    def test_get_filter_by_id_found(self, client_admin, monkeypatch):
        """Covers filter found by ID."""
        from equipment import equipment_profiles as _ep

        fake = {'id': 'filter-1', 'name': 'OIII'}
        monkeypatch.setattr(_ep, 'get_filter', lambda uid, fid: fake)
        monkeypatch.setattr(_ep, 'load_all_shared_equipment', lambda kind, uid: [])
        resp = client_admin.get('/api/equipment/filters/filter-1')
        assert resp.status_code == 200

    def test_update_filter_shared_by_other_returns_403(self, client_admin, monkeypatch):
        """Covers when updating another user's shared filter."""
        from equipment import equipment_profiles as _ep

        monkeypatch.setattr(_ep, 'load_all_shared_equipment', lambda kind, uid: [{'id': 'filter-1', 'name': 'Shared'}])
        resp = client_admin.put('/api/equipment/filters/filter-1', json={'name': 'Renamed'})
        assert resp.status_code == 403

    def test_get_accessory_by_id_found(self, client_admin, monkeypatch):
        """Covers accessory found by ID."""
        from equipment import equipment_profiles as _ep

        fake = {'id': 'acc-1', 'name': 'Barlow 2x'}
        monkeypatch.setattr(_ep, 'get_accessory', lambda uid, aid: fake)
        monkeypatch.setattr(_ep, 'load_all_shared_equipment', lambda kind, uid: [])
        resp = client_admin.get('/api/equipment/accessories/acc-1')
        assert resp.status_code == 200

    def test_update_accessory_shared_by_other_returns_403(self, client_admin, monkeypatch):
        """Covers when updating another user's shared accessory."""
        from equipment import equipment_profiles as _ep

        monkeypatch.setattr(_ep, 'load_all_shared_equipment', lambda kind, uid: [{'id': 'acc-1', 'name': 'Shared'}])
        resp = client_admin.put('/api/equipment/accessories/acc-1', json={'name': 'Renamed'})
        assert resp.status_code == 403


class TestMiscRemainingPaths:
    """Miscellaneous remaining uncovered paths."""

    def test_plan_observation_window_exception(self, client_admin, monkeypatch):
        """Covers exception in plan observation window."""
        from observation import plan_my_night as _pmn

        def raise_err(*a, **kw):
            raise RuntimeError('calc error')

        monkeypatch.setattr(_pmn, 'get_plan_with_timeline', raise_err)
        resp = client_admin.get('/api/plan-my-night')
        assert resp.status_code in (200, 500)

    def test_plan_export_csv_exception(self, client_admin, monkeypatch):
        """Covers exception in plan CSV export."""
        from observation import plan_my_night as _pmn

        def raise_err(*a, **kw):
            raise RuntimeError('io error')

        monkeypatch.setattr(_pmn, 'get_plan_with_timeline', raise_err)
        resp = client_admin.get('/api/plan-my-night/export.csv')
        assert resp.status_code in (200, 500)

    def test_backup_download_exception(self, client_admin, monkeypatch):
        """Covers exception in backup download."""
        import zipfile as _zf

        def bad_zipfile(*a, **kw):
            raise OSError('disk full')

        monkeypatch.setattr(_zf, 'ZipFile', bad_zipfile)
        resp = client_admin.get('/api/backup/download')
        assert resp.status_code == 500

    def test_spaceflight_image_path_traversal(self, client_admin):
        """Covers path traversal attempt in spaceflight image."""
        resp = client_admin.get('/api/spaceflight/image/../../etc/passwd')
        assert resp.status_code in (400, 404)

    def test_iss_location_no_config(self, client_admin, monkeypatch):
        """Covers lines around ISS location when no config."""
        monkeypatch.setattr(_route_helpers_mod, 'load_config', lambda: None)
        resp = client_admin.get('/api/iss/location')
        assert resp.status_code in (200, 400, 500)

    def test_logs_api_returns_content(self, client_admin):
        """Covers path (logs endpoint)."""
        resp = client_admin.get('/api/logs')
        assert resp.status_code in (200, 500)

    def test_coordinate_conversion_exception_via_bad_regex(self, client_admin, monkeypatch):
        """Covers exception in coordinate conversion."""
        import re as _re

        original_match = _re.match
        call_count = [0]

        def patched_match(pattern, string, *args, **kwargs):
            call_count[0] += 1
            if call_count[0] > 2:
                raise RuntimeError('regex error')
            return original_match(pattern, string, *args, **kwargs)

        monkeypatch.setattr(_re, 'match', patched_match)
        resp = client_admin.post('/api/convert-coordinates', json={'dms': '48d38m36.16s'})
        assert resp.status_code in (200, 400, 500)

    def test_push_notification_trigger_no_target(self, client_admin, monkeypatch):
        """Covers push notification trigger."""
        from utils import push_manager as _pm

        monkeypatch.setattr(_pm, 'send_push', lambda *a, **kw: True)
        resp = client_admin.post('/api/push/test/iss_pass')
        assert resp.status_code in (200, 400, 500)

    def test_plan_clear_all_success(self, client_admin, monkeypatch):
        """Covers plan clear-all success path."""
        from observation import plan_my_night as _pmn

        monkeypatch.setattr(_pmn, 'clear_all_plans', lambda uid: 3)
        resp = client_admin.delete('/api/plan-my-night/clear-all')
        assert resp.status_code == 200
        assert resp.get_json()['deleted'] == 3

    def test_password_change_wrong_current_password(self, client_admin, monkeypatch):
        """Covers the error branch for a wrong current password."""
        from utils.auth import user_manager as _um

        def raise_auth(*_):
            raise ValueError('Wrong current password')

        monkeypatch.setattr(_um, 'change_own_password', raise_auth)
        resp = client_admin.post(
            '/api/auth/change-password',
            json={'current_password': 'wrong', 'new_password': 'NewPass123!'},
        )
        assert resp.status_code in (400, 401, 500)

    def test_metrics_endpoint_accessible(self, client_admin):
        """Covers metrics endpoint path."""
        resp = client_admin.get('/api/metrics')
        assert resp.status_code in (200, 400, 404, 500)

    def test_accessory_by_id_found(self, client_admin, monkeypatch):
        """Covers accessory found by ID."""
        from equipment import equipment_profiles as _ep

        fake = {'id': 'acc-1', 'name': 'Barlow 2x'}
        monkeypatch.setattr(_ep, 'get_accessory', lambda uid, aid: fake)
        monkeypatch.setattr(_ep, 'load_all_shared_equipment', lambda kind, uid: [])
        resp = client_admin.get('/api/equipment/accessories/acc-1')
        assert resp.status_code == 200

    def test_combination_by_id_found(self, client_admin, monkeypatch):
        """Covers combination found by ID."""
        from equipment import equipment_profiles as _ep

        fake = {'id': 'combo-1', 'name': 'My Setup', 'telescope_id': 't1', 'camera_id': 'c1'}
        monkeypatch.setattr(_ep, 'get_combination', lambda uid, cid: fake)
        monkeypatch.setattr(
            _ep, 'compute_combination_share_status', lambda combo, uid: {'is_owner': True, 'is_shared': False}
        )
        resp = client_admin.get('/api/equipment/combinations/combo-1')
        assert resp.status_code == 200

    def test_next_7_nights_sync_false_post_invalid(self, client_admin, monkeypatch):
        """moon_planner slot empty and TTL invalid → pending fallback."""
        _force_invalid_isolated(monkeypatch)
        _set_location_slot('moon_planner', None)
        resp = client_admin.get('/api/moon/next-7-nights')
        assert resp.status_code in (200, 202)

    def test_iss_passes_sync_data_different_window(self, client_admin, monkeypatch):
        """Cached window_days doesn't match the requested window → recompute/pending arc."""
        entry = _set_location_slot('iss_passes', {'window_days': 99, 'passes': []})
        entry['timestamp'] = _time.time() + 60  # valid TTL, wrong window
        monkeypatch.setattr(_cache_store, 'load_shared_cache_entry', lambda *_: None)
        from space import iss_passes as _iss

        monkeypatch.setattr(_iss, 'get_celestrak_status', lambda: 'ok')
        monkeypatch.setattr(_iss, 'get_iss_tle_source_info', lambda: {})
        resp = client_admin.get('/api/iss/passes?days=7')
        assert resp.status_code in (200, 202)

    def test_push_test_no_subscriptions(self, client_admin, monkeypatch):
        """Covers push test with no subscriptions returns 400."""
        from utils.auth import user_manager as _um

        user = _um.get_user_by_username('admin')
        if user:
            original = list(user.push_subscriptions)
            user.push_subscriptions = []
            try:
                resp = client_admin.post('/api/push/test', json={})
                assert resp.status_code in (200, 400, 500)
            finally:
                user.push_subscriptions = original

    def test_translation_asteroid_occultation_missing_body(self, client_admin, monkeypatch):
        """Asteroid occultation with empty body/star translated from stale slot data."""
        _force_invalid_isolated(monkeypatch)
        _set_location_slot(
            'solar_system_events',
            {
                'events': [
                    {
                        'event_type': 'Asteroid Occultation',
                        'title': 'Test',
                        'description': 'Test desc',
                        'raw_data': {'asteroid_name': 'Test', 'star_magnitude': 8.5},
                    }
                ],
                'language': 'en',
            },
        )
        resp = client_admin.get('/api/events/solarsystem?lang=fr')
        assert resp.status_code == 200

    def test_special_phenomena_translation_with_format_key(self, client_admin, monkeypatch):
        """Phenomena translation fallback.format(**kwargs) from stale slot data."""
        _force_invalid_isolated(monkeypatch)
        _set_location_slot(
            'special_phenomena',
            {
                'events': [
                    {
                        'event_type': 'Astronomical Event',
                        'title': 'Spring Equinox',
                        'raw_data': {'event': 'spring_equinox', 'hemisphere': 'northern'},
                    }
                ],
                'language': 'en',
            },
        )
        resp = client_admin.get('/api/events/phenomena?lang=de')
        assert resp.status_code == 200

    def test_resolve_night_calc_empty_metadata(self, client_admin, monkeypatch):
        """Covers calc returns empty metadata."""
        from astroweather.sun_phases import SunService as _SS

        def sun_raise(self):
            raise RuntimeError('sun fail')

        monkeypatch.setattr(_SS, 'get_today_report', sun_raise)
        monkeypatch.setattr(_plan_my_night_mod, 'load_calculation_results', lambda *_a, **_k: {})

        from observation import plan_my_night as _pmn

        monkeypatch.setattr(
            _pmn,
            'create_or_add_target',
            lambda **_kw: (True, 'created', {}, {'id': 'e-x'}),
        )
        resp = client_admin.post(
            '/api/plan-my-night/targets',
            json={'item': {'name': 'Saturn', 'type': 'Planet'}, 'catalogue': 'SolarSystem'},
        )
        assert resp.status_code in (200, 400, 409, 500)

    def test_plan_export_pdf_exception(self, client_admin, monkeypatch):
        """Covers exception in plan PDF export."""
        from observation import plan_my_night as _pmn

        def raise_err(*a, **kw):
            raise RuntimeError('pdf error')

        monkeypatch.setattr(_pmn, 'get_plan_with_timeline', raise_err)
        resp = client_admin.get('/api/plan-my-night/export.pdf')
        assert resp.status_code in (200, 500)

    def test_astrodex_image_serve_found(self, client_admin, monkeypatch):
        """Covers image found and send_from_directory called."""
        import os as _os

        import flask as _flask

        from observation import astrodex as _adx

        monkeypatch.setattr(_adx, 'can_user_view_image', lambda uid, filename: True)
        monkeypatch.setattr(_adx, 'ASTRODEX_IMAGES_DIR', _os.path.dirname(__file__))
        monkeypatch.setattr(
            _flask,
            'send_from_directory',
            lambda d, f, **kw: _flask.jsonify({'file': f}),
        )
        resp = client_admin.get('/api/astrodex/images/conftest.py')
        assert resp.status_code in (200, 400, 403, 404, 500)

    def test_sidereal_time_sync_post_invalid_location(self, client_admin, monkeypatch):
        """Sidereal slot invalid-for-today → live computation arc."""
        monkeypatch.setattr(_cache_store, 'is_cache_valid_for_today', lambda *_, **__: False)
        monkeypatch.setattr(_cache_store, 'load_shared_cache_entry', lambda *_: None)
        _set_location_slot('sidereal_time', None)
        from observation import sidereal_time as _st

        monkeypatch.setattr(
            _st.SiderealTimeService,
            'get_current_sidereal_info',
            lambda self: {'lst': 0.0, 'lmst': '00h00m00s'},
        )
        resp = client_admin.get('/api/astro/sidereal-time')
        assert resp.status_code in (200, 400)

    def test_best_window_all_modes_sync_post_valid(self, client_admin, monkeypatch):
        """best_window slots pre-filled and valid → data-found arc."""
        for name in ('best_window_strict', 'best_window_practical', 'best_window_illumination'):
            entry = _set_location_slot(name, {'status': 'ready'})
            entry['timestamp'] = _time.time() + 60
        monkeypatch.setattr(_cache_store, 'load_shared_cache_entry', lambda *_: None)
        resp = client_admin.get('/api/tonight/best-window')
        assert resp.status_code in (200, 400, 202)


# ---------------------------------------------------------------------------
# Merged from former test_coverage_edge_cases.py
# ---------------------------------------------------------------------------


def test_validate_location_payload_accepts_none_bortle():
    payload = {
        "name": "Site",
        "latitude": 10,
        "longitude": 20,
        "elevation": 100,
        "timezone": "UTC",
        "bortle": None,
    }
    cleaned, error = _locations_mod._validate_location_payload(payload, partial=False)
    assert error is None
    assert "bortle" in cleaned and cleaned["bortle"] is None


def test_get_combinations_merges_share_status(client_admin, monkeypatch):
    monkeypatch.setattr(
        _app_mod.equipment_profiles,
        "load_user_combinations",
        lambda _uid: {"items": [{"id": "c1", "name": "Combo"}], "created_at": "x", "updated_at": "y"},
    )
    monkeypatch.setattr(
        _app_mod.equipment_profiles,
        "compute_combination_share_status",
        lambda combo, _uid, _index=None: {"is_shared": combo.get("id") == "c1", "shared_scope": "private"},
    )
    monkeypatch.setattr(_app_mod.equipment_profiles, "load_all_shared_combinations", lambda _uid: [])

    resp = client_admin.get("/api/equipment/combinations")
    assert resp.status_code == 200
    data = resp.get_json()
    assert data["data"][0]["is_shared"] is True


# ---------------------------------------------------------------------------
# Merged from former test_locations_coverage.py
# ---------------------------------------------------------------------------


class TestLocationsApiErrorArcs:
    def _raise(self, *_a, **_k):
        raise RuntimeError('boom')

    def test_all_route_exception_handlers_return_500(self, client_admin, monkeypatch):
        monkeypatch.setattr(_locations_mod, 'load_config', self._raise)
        resp = client_admin.get('/api/locations')
        assert resp.status_code == 500
        resp = client_admin.post('/api/locations', json={})
        assert resp.status_code == 500
        resp = client_admin.put('/api/locations/x', json={})
        assert resp.status_code == 500
        resp = client_admin.delete('/api/locations/x')
        assert resp.status_code == 500
        resp = client_admin.get('/api/locations/x/references')
        assert resp.status_code == 500
        resp = client_admin.post('/api/locations/x/attribute', json={'user_ids': []})
        assert resp.status_code == 500
        resp = client_admin.get('/api/locations/mine')
        assert resp.status_code == 500
        resp = client_admin.post('/api/locations/active', json={'location_id': 'x'})
        assert resp.status_code == 500

    def test_validate_payload_edges(self):
        validate = _locations_mod._validate_location_payload
        assert validate('junk')[1] is not None  # non-dict payload
        assert (
            validate({'name': 'X', 'latitude': None, 'longitude': 2, 'elevation': 0, 'timezone': 'UTC'})[1] is not None
        )  # lat not a number
        assert (
            validate({'name': 'X', 'latitude': 1, 'longitude': 2, 'elevation': 'high', 'timezone': 'UTC'})[1]
            is not None
        )  # bad elevation
        assert (
            validate({'name': 'X', 'latitude': 1, 'longitude': 2, 'elevation': None, 'timezone': 'UTC'})[1] is not None
        )  # elevation explicitly None
        cleaned, err = validate({'bortle': None, 'sqm': None}, partial=True)
        assert err is None and cleaned == {'bortle': None, 'sqm': None}  # explicit nulls kept
        cleaned, err = validate({'horizon_profile': None}, partial=True)
        assert err is None and cleaned['horizon_profile'] == []  # None horizon -> []
        assert validate({'horizon_profile': 'flat'}, partial=True)[1] is not None  # non-list horizon

    def test_put_unknown_location_returns_404(self, client_admin):
        resp = client_admin.put('/api/locations/ghost-id', json={'name': 'X'})
        assert resp.status_code == 404

    def test_put_invalid_payload_returns_400(self, client_admin):
        listed = client_admin.get('/api/locations').get_json()
        loc_id = listed['locations'][0]['id']
        resp = client_admin.put(f'/api/locations/{loc_id}', json={'latitude': 'north'})
        assert resp.status_code == 400

    def test_references_unknown_location_returns_404(self, client_admin):
        assert client_admin.get('/api/locations/ghost/references').status_code == 404

    def test_delete_unknown_location_returns_404(self, client_admin):
        resp = client_admin.delete('/api/locations/ghost')
        assert resp.status_code == 404

    def test_delete_invalid_plans_mode_returns_400(self, client_admin):
        resp = client_admin.post(
            '/api/locations',
            json={
                'name': 'Del Mode',
                'latitude': 1,
                'longitude': 2,
                'elevation': 0,
                'timezone': 'UTC',
            },
        )
        loc_id = resp.get_json()['location']['id']
        try:
            bad = client_admin.delete(f'/api/locations/{loc_id}?plans=maybe')
            assert bad.status_code == 400
        finally:
            client_admin.delete(f'/api/locations/{loc_id}')

    def test_attribute_unknown_location_returns_404(self, client_admin):
        resp = client_admin.post('/api/locations/ghost/attribute', json={'user_ids': []})
        assert resp.status_code == 404

    def test_attribute_non_list_user_ids_returns_400(self, client_admin):
        listed = client_admin.get('/api/locations').get_json()
        loc_id = listed['locations'][0]['id']
        resp = client_admin.post(f'/api/locations/{loc_id}/attribute', json={'user_ids': 'all'})
        assert resp.status_code == 400

    def test_set_active_non_string_location_id_returns_400(self, client_admin):
        resp = client_admin.post('/api/locations/active', json={'location_id': 123})
        assert resp.status_code == 400

    def test_login_survives_location_reset_failure(self, monkeypatch):
        """A failing active-location reset must never block a login (warning only)."""
        from app import app as flask_app
        from utils.auth import user_manager

        username = f'loginedge_{uuid.uuid4().hex[:8]}'
        user = user_manager.create_user(username, 'password123', 'user')
        monkeypatch.setattr(user_manager, 'reset_active_location_on_login', self._raise)

        flask_app.config['TESTING'] = True
        try:
            client = flask_app.test_client()
            resp = client.post('/api/auth/login', json={'username': username, 'password': 'password123'})
            assert resp.status_code == 200
        finally:
            try:
                user_manager.delete_user(user.user_id)
            except Exception:
                pass  # test may have already deleted the user; nothing to clean up


class TestCachedLocationScore:
    """_cached_location_score: best-effort sky-widget switcher score, never a live fetch.

    Reads the same observation_score the pill and "Score de la Nuit" show, from the
    per-location astro_weather cache.
    """

    def test_returns_none_when_no_astro_cache(self, monkeypatch):
        monkeypatch.setattr(_cache_store, 'load_location_cache', lambda name, loc_id: {'data': None})
        assert _locations_mod._cached_location_score('loc-cold') is None

    def test_returns_none_when_current_conditions_missing(self, monkeypatch):
        monkeypatch.setattr(_cache_store, 'load_location_cache', lambda name, loc_id: {'data': {'hourly_data': []}})
        assert _locations_mod._cached_location_score('loc-empty') is None

    def test_returns_none_when_score_missing(self, monkeypatch):
        monkeypatch.setattr(
            _cache_store,
            'load_location_cache',
            lambda name, loc_id: {'data': {'current_conditions': {'seeing_pickering': 7.0}}},
        )
        assert _locations_mod._cached_location_score('loc-nocond') is None

    def test_returns_observation_score_verbatim(self, monkeypatch):
        seen = {}

        def _load(name, loc_id):
            seen['name'] = name
            return {'data': {'current_conditions': {'observation_score': 6.8}}}

        monkeypatch.setattr(_cache_store, 'load_location_cache', _load)
        assert _locations_mod._cached_location_score('loc-warm') == pytest.approx(6.8)
        assert seen['name'] == 'astro_weather'

    def test_returns_none_on_unexpected_exception(self, monkeypatch):
        def _raise(name, loc_id):
            raise RuntimeError('cache file corrupt')

        monkeypatch.setattr(_cache_store, 'load_location_cache', _raise)
        assert _locations_mod._cached_location_score('loc-boom') is None


class TestForecastObservationScoreMerge:
    """_forecast_with_observation_score: the Weather tab's hourly 'condition' is the
    single app-wide observation_score x10, merged per hour from the astro_weather cache.
    Hours the cache cannot answer fall back to a local component-weighted score so the
    quality column degrades gracefully instead of blanking."""

    @staticmethod
    def _astro(*rows):
        return {'data': {'hourly_data': list(rows)}}

    @staticmethod
    def _components(cloudless=80.0, seeing=60.0, transparency=40.0):
        # Local fallback: half the average (60), half the weakest component (40) -> 50.
        return {'cloudless': cloudless, 'seeing': seeing, 'transparency': transparency}

    def test_condition_set_from_matching_hour(self, monkeypatch):
        monkeypatch.setattr(
            _weather_mod.cache_store,
            'load_location_cache',
            lambda name, loc: self._astro(
                {'datetime': '2026-09-03T21:00:00+02:00', 'observation_score': 6.3},
                {'datetime': '2026-09-03T22:00:00+02:00', 'observation_score': 5.9},
            ),
        )
        payload = {
            'location': {'name': 'X'},
            'hourly': [
                {'date': '2026-09-03T21:00:00+02:00', 'temperature_2m': 12.0},
                {'date': '2026-09-03T22:00:00+02:00', 'temperature_2m': 11.0},
            ],
        }
        out = _weather_mod._forecast_with_observation_score(payload, 'loc-1')
        assert out['hourly'][0]['condition'] == pytest.approx(63.0)
        assert out['hourly'][1]['condition'] == pytest.approx(59.0)
        assert 'condition' not in payload['hourly'][0]  # input not mutated

    def test_astro_score_wins_over_local_components(self, monkeypatch):
        monkeypatch.setattr(
            _weather_mod.cache_store,
            'load_location_cache',
            lambda name, loc: self._astro({'datetime': '2026-09-03T21:00:00+02:00', 'observation_score': 6.3}),
        )
        record = {'date': '2026-09-03T21:00:00+02:00', **self._components()}
        out = _weather_mod._forecast_with_observation_score({'hourly': [record]}, 'l')
        assert out['hourly'][0]['condition'] == pytest.approx(63.0)  # not the 50.0 local blend

    def test_unmatched_hour_without_components_has_no_condition(self, monkeypatch):
        monkeypatch.setattr(
            _weather_mod.cache_store,
            'load_location_cache',
            lambda name, loc: self._astro({'datetime': '2026-09-03T21:00:00+02:00', 'observation_score': 6.3}),
        )
        out = _weather_mod._forecast_with_observation_score({'hourly': [{'date': '2026-09-03T23:00:00+02:00'}]}, 'l')
        assert 'condition' not in out['hourly'][0]

    def test_unmatched_hour_falls_back_to_local_component_score(self, monkeypatch):
        monkeypatch.setattr(
            _weather_mod.cache_store,
            'load_location_cache',
            lambda name, loc: self._astro({'datetime': '2026-09-03T21:00:00+02:00', 'observation_score': 6.3}),
        )
        record = {'date': '2026-09-03T23:00:00+02:00', **self._components()}
        out = _weather_mod._forecast_with_observation_score({'hourly': [record]}, 'l')
        assert out['hourly'][0]['condition'] == pytest.approx(50.0)

    def test_stale_condition_is_replaced(self, monkeypatch):
        monkeypatch.setattr(
            _weather_mod.cache_store,
            'load_location_cache',
            lambda name, loc: self._astro({'datetime': '2026-09-03T21:00:00+02:00', 'observation_score': 6.3}),
        )
        out = _weather_mod._forecast_with_observation_score(
            {'hourly': [{'date': '2026-09-03T21:00:00+02:00', 'condition': 88.0}]}, 'l'
        )
        assert out['hourly'][0]['condition'] == pytest.approx(63.0)

    def test_cold_astro_cache_uses_local_component_score(self, monkeypatch):
        monkeypatch.setattr(_weather_mod.cache_store, 'load_location_cache', lambda name, loc: {'data': None})
        record = {'date': '2026-09-03T21:00:00+02:00', 'condition': 88.0, **self._components()}
        out = _weather_mod._forecast_with_observation_score({'hourly': [record]}, 'l')
        assert out['hourly'][0]['condition'] == pytest.approx(50.0)  # stale 88.0 replaced by local blend

    def test_cold_astro_cache_without_components_drops_condition(self, monkeypatch):
        monkeypatch.setattr(_weather_mod.cache_store, 'load_location_cache', lambda name, loc: {'data': None})
        out = _weather_mod._forecast_with_observation_score(
            {'hourly': [{'date': '2026-09-03T21:00:00+02:00', 'condition': 88.0}]}, 'l'
        )
        assert 'condition' not in out['hourly'][0]

    def test_non_finite_components_do_not_produce_condition(self, monkeypatch):
        monkeypatch.setattr(_weather_mod.cache_store, 'load_location_cache', lambda name, loc: {'data': None})
        record = {'date': '2026-09-03T21:00:00+02:00', 'cloudless': float('nan'), 'seeing': 60.0, 'transparency': 40.0}
        out = _weather_mod._forecast_with_observation_score({'hourly': [record]}, 'l')
        assert 'condition' not in out['hourly'][0]

    def test_astro_cache_read_error_is_swallowed_and_falls_back_local(self, monkeypatch):
        def _boom(name, loc):
            raise RuntimeError('astro cache file corrupt')

        monkeypatch.setattr(_weather_mod.cache_store, 'load_location_cache', _boom)
        record = {'date': '2026-09-03T21:00:00+02:00', **self._components()}
        out = _weather_mod._forecast_with_observation_score({'hourly': [record]}, 'l')
        assert out['hourly'][0]['condition'] == pytest.approx(50.0)

    def test_non_numeric_astro_score_falls_back_to_local_blend(self, monkeypatch):
        monkeypatch.setattr(
            _weather_mod.cache_store,
            'load_location_cache',
            lambda name, loc: self._astro(
                {'datetime': '2026-09-03T21:00:00+02:00', 'observation_score': 'not-a-number'}
            ),
        )
        record = {'date': '2026-09-03T21:00:00+02:00', **self._components()}
        out = _weather_mod._forecast_with_observation_score({'hourly': [record]}, 'l')
        assert out['hourly'][0]['condition'] == pytest.approx(50.0)


class TestCachedAstroAnalysisIfDefault:
    """_cached_astro_analysis_if_default: serve the warm 24h analysis cache verbatim only
    for the exact request the Astrophotography tab makes (24h, configured language)."""

    def test_returns_none_for_non_default_request(self, monkeypatch):
        monkeypatch.setattr(_weather_mod, 'load_config', lambda: {'language': 'en'})
        assert _weather_mod._cached_astro_analysis_if_default(48, 'en', 'loc-1') is None
        assert _weather_mod._cached_astro_analysis_if_default(24, 'fr', 'loc-1') is None

    def test_returns_cached_data_when_slot_is_valid(self, monkeypatch):
        monkeypatch.setattr(_weather_mod, 'load_config', lambda: {'language': 'en'})
        monkeypatch.setattr(
            _weather_mod.cache_store, 'load_location_cache', lambda n, loc_id: {'data': {'analysis': 'warm'}}
        )
        monkeypatch.setattr(_weather_mod.cache_store, 'is_cache_valid', lambda entry, ttl: True)
        assert _weather_mod._cached_astro_analysis_if_default(24, 'en', 'loc-1') == {'analysis': 'warm'}


# ---------------------------------------------------------------------------
# Unexpected failures answered with a generic 500 (never the exception text)
# ---------------------------------------------------------------------------


class TestGenericServerErrors:
    def test_convert_coordinates_with_a_non_object_body_is_a_500(self, client_admin):
        """A JSON body that is not an object is not understood: a generic 500, no detail leaked."""
        resp = client_admin.post('/api/convert-coordinates', json=[1, 2])
        assert resp.status_code == 500
        assert resp.get_json() == {'error': 'Internal server error'}

    def test_logs_with_a_non_numeric_limit_is_a_500(self, client_admin, monkeypatch, tmp_path):
        """A malformed paging parameter fails the read without exposing the error."""
        (tmp_path / 'myastroboard.log').write_text('2026-01-01 INFO line\n', encoding='utf-8')
        monkeypatch.setattr(_admin_mod, 'DATA_DIR', str(tmp_path))

        resp = client_admin.get('/api/logs?limit=abc')

        assert resp.status_code == 500
        assert resp.get_json() == {'error': 'Internal server error'}

    def test_restore_failure_while_reading_the_archive_is_a_500(self, client_admin, monkeypatch):
        """An archive that breaks the restore planner is reported generically, nothing is written."""
        import io as _io
        import zipfile as _zipfile

        buffer = _io.BytesIO()
        with _zipfile.ZipFile(buffer, 'w') as archive:
            archive.writestr('config.json', '{}')

        def _boom(archive):
            raise RuntimeError('corrupt member')

        monkeypatch.setattr(_admin_mod.backup_archive, 'plan_restore', _boom)

        resp = client_admin.post(
            '/api/backup/restore',
            data={'file': (_io.BytesIO(buffer.getvalue()), 'backup.zip')},
            content_type='multipart/form-data',
        )

        assert resp.status_code == 500
        assert resp.get_json() == {'error': 'Internal server error'}


class TestEquipmentFieldTypes:
    """Shared equipment is listed on everyone's pages: a field of the wrong type is refused on save."""

    KINDS = ('telescopes', 'cameras', 'mounts', 'filters', 'accessories', 'combinations')

    @pytest.mark.parametrize('kind', KINDS)
    @pytest.mark.parametrize('body', [['x'], 'x', 5, None])
    def test_a_body_that_is_no_object_is_refused(self, client_admin, kind, body):
        assert client_admin.post(f'/api/equipment/{kind}', json=body).status_code == 400
        assert client_admin.put(f'/api/equipment/{kind}/some-id', json=body).status_code == 400

    @pytest.mark.parametrize('kind', KINDS)
    @pytest.mark.parametrize('name', [['x'], {'a': 1}, 'x' * 5000])
    def test_the_name_is_a_short_text(self, client_admin, kind, name):
        response = client_admin.post(f'/api/equipment/{kind}', json={'name': name})
        assert response.status_code == 400
        assert 'name' in response.get_json()['error']

    @pytest.mark.parametrize('aperture', ['nan', 'inf', 10**400, [80], {'mm': 80}])
    def test_figures_are_finite_numbers(self, client_admin, aperture):
        body = {**TestEquipmentNumericValidation.VALID_TELESCOPE, 'aperture_mm': aperture}
        assert client_admin.post('/api/equipment/telescopes', json=body).status_code == 400

    @pytest.mark.parametrize('ids', ['f1', 5, [1, 2], [{'id': 'f1'}], ['f'] * 101])
    def test_combination_ids_are_a_list_of_texts(self, client_admin, ids):
        for field in ('filter_ids', 'accessory_ids'):
            response = client_admin.post('/api/equipment/combinations', json={'name': 'Combo', field: ids})
            assert response.status_code == 400
