"""
Authentication and User Management Module
Handles user authentication, authorization, and session management
"""

import copy
import json
import os
import re
import secrets
import threading
import time
import uuid
from collections.abc import Callable
from contextlib import contextmanager
from datetime import UTC, datetime
from functools import wraps
from typing import Any, Concatenate, TypeGuard

import pyotp
from flask import Response, jsonify, request, session

# pyotp re-exports TOTP only implicitly (py.typed since 2.12), so pyright needs the defining module.
from pyotp.exceptions import OTPVerificationError
from pyotp.totp import TOTP
from werkzeug.security import check_password_hash, generate_password_hash

from db import bootstrap as db_bootstrap
from db import users_store
from db.engine import data_dir as db_data_dir
from db.engine import transaction as db_transaction
from db.legacy_sources import legacy_users_file_pending
from utils import account_sessions, demo_mode, user_identity
from utils.i18n_utils import SUPPORTED_LANGUAGES
from utils.logging_config import get_logger
from utils.lru_cache import LruCache
from utils.push_subscriptions import stored_subscriptions, with_subscription, without_endpoint, without_session
from utils.user_data import purge_user_files

logger = get_logger(__name__)

# User roles
ROLE_ADMIN = 'admin'
ROLE_USER = 'user'
ROLE_READ_ONLY = 'read-only'

# Account scope: a 'local' account may only sign in from a trusted network
# (see utils/security_settings.py). Every account is 'global' unless told otherwise.
ACCOUNT_SCOPE_GLOBAL = 'global'
ACCOUNT_SCOPE_LOCAL = 'local'
ALLOWED_ACCOUNT_SCOPES = {ACCOUNT_SCOPE_GLOBAL, ACCOUNT_SCOPE_LOCAL}

# Issuer shown by the authenticator app next to the account name
TOTP_ISSUER = 'MyAstroBoard'

# pyotp verifies the current 30s step plus one step either side, tolerating a
# +/-30s clock drift between the server and the authenticator device.
TOTP_VALID_WINDOW = 1

# Default admin credentials
DEFAULT_ADMIN_USERNAME = 'admin'
DEFAULT_ADMIN_PASSWORD = 'admin'
# Password hash -> whether it is the default password: see User.is_using_default_password.
_default_password_checks = LruCache(1000)

# What a password is checked against when no account has the name typed: see UserManager.authenticate
_NO_ACCOUNT_PASSWORD_HASH = generate_password_hash(secrets.token_urlsafe(16))

# User customization defaults and allowed values
# The sub-tabs a user can open the app on, per main tab, in their on-screen order. Kept in
# step with startupSubtabsByMain in static/js/auth.js (tests/utils/test_auth.py checks it).
STARTUP_SUBTABS_BY_MAIN: dict[str, tuple[str, ...]] = {
    'forecast-astro': ('astro-weather', 'window', 'moon', 'planets', 'sun', 'aurora', 'calendar'),
    'forecast-weather': ('weather', 'seeing', 'trend'),
    'skytonight': (
        'skytonight-plot',
        'skytonight-report',
        'skytonight-beginner',
        'skytonight-bodies',
        'skytonight-comets',
        'skytonight-transients',
        'plan-my-night',
    ),
    'spaceflight': ('launches', 'astronauts', 'space-events', 'orbital-stations'),
    'astrodex': (
        'astrodex',
        'observation-log',
        'projects',
        'analytics',
        'progress',
        'wishlist',
        'photo-map',
        'catalogue-collection',
    ),
    'community': ('community-activity', 'community-members'),
    # Its sub-tabs depend on the connectors turned on: the first one opens
    'observatory': (),
    'equipment': ('combinations', 'fov', 'exposure-calc', 'telescopes', 'cameras', 'mounts', 'filters', 'accessories'),
    'my-settings': ('customize', 'profile', 'location', 'notifications', 'security'),
    'parameters': (
        'locations',
        'skytonight-settings',
        'sharing',
        'network',
        'connectors',
        'logs',
        'users',
        'metrics',
        'backup-restore',
    ),
}
ALLOWED_STARTUP_MAIN_TABS = set(STARTUP_SUBTABS_BY_MAIN)
ALLOWED_STARTUP_SUBTABS = {subtab for subtabs in STARTUP_SUBTABS_BY_MAIN.values() for subtab in subtabs}
# Saved startup choices whose sub-tab moved or was renamed: (main, sub) -> (main, sub)
_MOVED_STARTUP_SUBTABS = {
    ('astrodex', 'plan-my-night'): ('skytonight', 'plan-my-night'),  # v1.10
    ('spaceflight', 'iss'): ('spaceflight', 'orbital-stations'),
    ('parameters', 'configuration'): ('parameters', 'skytonight-settings'),  # v1.11, split in three
}
# A stored account may still hold one of these: it must stay valid, or one such account would
# fail the load of every account. sanitize_user_preferences() maps it to its new place.
_LEGACY_STARTUP_SUBTABS = {subtab for _main, subtab in _MOVED_STARTUP_SUBTABS}
ALLOWED_TIME_FORMATS = {'auto', '12h', '24h'}
ALLOWED_DENSITY_MODES = {'comfortable', 'compact'}
ALLOWED_THEME_MODES = {'auto', 'light', 'dark', 'red'}
ALLOWED_FIRST_DAY_OF_WEEK = {'monday', 'sunday'}
ALLOWED_LANGUAGES = set(SUPPORTED_LANGUAGES)
ALLOWED_EXPERIENCE_LEVELS = {'beginner', 'intermediate', 'advanced'}
# Upper bound on the stored "badges already seen" list: far above the number of badges, so
# it only rejects junk, never a real list.
MAX_ACHIEVEMENTS_SEEN = 200
# Saved SkyTonight DSO filter views: a short named list, each view holding the values of
# the DSO table filters (quick filters + advanced panel) exactly as the inputs hold them.
MAX_DSO_SAVED_VIEWS = 20
MAX_DSO_VIEW_NAME_LENGTH = 60
_DSO_VIEW_ID_RE = re.compile(r'^[a-z0-9-]{1,40}$')
# Free text and select values (search box, constellation, type, catalogue, difficulty,
# equipment combination id) and their length cap.
_DSO_VIEW_TEXT_FILTERS = {
    'filterRaw': 100,
    'constellation': 64,
    'typeVal': 64,
    'catalogueVal': 64,
    'difficultyVal': 64,
    'combinationId': 64,
}
# Numeric inputs of the advanced panel, kept as the input's string value ('' = unset).
_DSO_VIEW_NUMBER_FILTERS = {'sizeMin', 'sizeMax', 'sbMax', 'altMin', 'altStart', 'altEnd', 'maxIntegration'}
_DSO_VIEW_BOOL_FILTERS = {'fotoEnabled', 'fovFit'}
# Lists of location ids (uuid4 strings, at most constants.MAX_LOCATIONS presets): far above a real list.
MAX_PREFERENCE_LOCATION_IDS = 50
MAX_LOCATION_ID_LENGTH = 64
# Range of the numbers a notification trigger holds. Mirrors the fixed <select> options backing
# #notif-lead-<id> (1 min to 7 days), #notif-kp-threshold (Kp index, standardized 0-9) and
# #notif-magnitude-limit in templates/tabs/my_settings/notifications.html.
_TRIGGER_NUMBER_RANGES = {'lead_minutes': (1, 10080), 'kp_threshold': (0, 9), 'magnitude_limit': (8, 16)}

DEFAULT_USER_PREFERENCES = {
    'startup_main_tab': 'forecast-astro',
    'startup_subtab': 'astro-weather',
    'time_format': 'auto',
    'density': 'comfortable',
    'theme_mode': 'auto',
    'first_day_of_week': 'monday',
    'language': 'en',
    'experience_level': 'advanced',
    'beginner_catalog_enabled': True,
    'recommendations_enabled': True,
    # v1.6: publish this user's own Astrodex / plan activity through the MQTT connector.
    # Off by default and user-scoped: an admin enables the connector, never another user's data.
    'mqtt_publish_enabled': False,
    # v1.9 My Progress: badges can be turned off; the ids of the badges already pointed
    # out (so a new one is announced once); the year whose end-of-year review highlight
    # the user dismissed.
    'achievements_enabled': True,
    'achievements_seen': [],
    'year_review_dismissed': None,
    # SkyTonight: named DSO filter views the user saved (validate_dso_saved_views).
    'dso_saved_views': [],
    'wizard': {
        'completed': False,
        'skipped': False,
    },
    'notifications': {
        'enabled': True,
        'permission_asked': False,
        'disabled_location_ids': [],
        'triggers': {
            'N1': {'enabled': True, 'lead_minutes': 15},
            'N2': {'enabled': True, 'lead_minutes': 5},
            'N3': {'enabled': True, 'lead_minutes': 10},
            'N4': {'enabled': True, 'lead_minutes': 30},
            'N5': {'enabled': True, 'lead_minutes': 30},
            'N6': {'enabled': True, 'lead_minutes': 20},
            'N7': {'enabled': True, 'kp_threshold': 6},
            'N8': {'enabled': True, 'lead_minutes': 10},
            # Lead time in day-equivalent minutes (2 days), like static/js/notifications.js
            'N9': {'enabled': True, 'lead_minutes': 2880},
            # Best night of the week: opt-in, it is planning news and not an event about to happen
            'N10': {'enabled': False},
            # Remarkable sky event (close conjunction, occultation, Lunar X): opt-in, added after N1-N9
            'N11': {'enabled': False, 'lead_minutes': 720},
            # New supernova or nova: opt-in; the limit is the magnitude it had when it was found
            'N12': {'enabled': False, 'magnitude_limit': 13},
        },
    },
    # Multi-location profiles (v1.2):
    # - attributed_location_ids: admin-assigned; empty = install default only
    # - default_location_id: durable "what I see when I connect" preference
    # - active_location_id: what drives calculations right now, this session
    # - order: user-chosen display order in the switcher
    'location': {
        'attributed_location_ids': [],
        'default_location_id': None,
        'active_location_id': None,
        'order': [],
    },
}


def is_storable_text(value: Any) -> TypeGuard[str]:
    """True for a string the database can hold (a JSON body may carry lone surrogates, UTF-8 cannot)."""
    if not isinstance(value, str):
        return False
    try:
        value.encode('utf-8')
    except UnicodeEncodeError:
        return False
    return True


def _is_choice(value: Any, allowed: set[str]) -> bool:
    return isinstance(value, str) and value in allowed


def _dso_view_filter_error(key: str, value: Any) -> str | None:
    """Return why one saved-view filter value is invalid, or None when it is valid."""
    if key in _DSO_VIEW_TEXT_FILTERS:
        if not is_storable_text(value) or len(value) > _DSO_VIEW_TEXT_FILTERS[key]:
            return f"{key} must be a string of at most {_DSO_VIEW_TEXT_FILTERS[key]} characters"
        return None
    if key in _DSO_VIEW_NUMBER_FILTERS:
        if not isinstance(value, str) or len(value) > 16:
            return f"{key} must be a number written as a string"
        if value.strip() == '':
            return None
        try:
            number = float(value)
        except ValueError:
            return f"{key} must be a number written as a string"
        if number != number or number in (float('inf'), float('-inf')):
            return f"{key} must be a finite number"
        return None
    if key in _DSO_VIEW_BOOL_FILTERS:
        return None if isinstance(value, bool) else f"{key} must be a boolean"
    if key == 'fotoThreshold':
        if not isinstance(value, (int, float)) or isinstance(value, bool) or not 0 <= value <= 1:
            return "fotoThreshold must be a number between 0 and 1"
        return None
    return f"unknown filter {key}"


def validate_dso_saved_views(views: Any) -> str | None:
    """Return why a ``dso_saved_views`` preference value is invalid, or None when it is valid.

    The value is a list of at most ``MAX_DSO_SAVED_VIEWS`` views, each
    ``{id, name, filters}`` with a unique id, a non-blank name and only known filter keys.
    """
    if not isinstance(views, list) or len(views) > MAX_DSO_SAVED_VIEWS:
        return f"must be a list of at most {MAX_DSO_SAVED_VIEWS} views"
    seen_ids: set[str] = set()
    for view in views:
        if not isinstance(view, dict) or set(view) - {'id', 'name', 'filters'}:
            return "each view must be an object with id, name and filters"
        view_id = view.get('id')
        if not isinstance(view_id, str) or not _DSO_VIEW_ID_RE.match(view_id) or view_id in seen_ids:
            return "each view needs a unique id"
        seen_ids.add(view_id)
        name = view.get('name')
        if not is_storable_text(name) or not name.strip() or len(name) > MAX_DSO_VIEW_NAME_LENGTH:
            return f"each view needs a name of 1 to {MAX_DSO_VIEW_NAME_LENGTH} characters"
        filters = view.get('filters')
        if not isinstance(filters, dict):
            return "each view needs a filters object"
        for key, value in filters.items():
            error = _dso_view_filter_error(str(key), value)
            if error:
                return error
    return None


def _is_location_id(value: Any) -> TypeGuard[str]:
    return is_storable_text(value) and len(value) <= MAX_LOCATION_ID_LENGTH


def _location_ids_error(value: Any) -> str | None:
    """Return why a list of location ids is invalid, or None when it is valid (or not set)."""
    if value is None:
        return None
    if not isinstance(value, list) or len(value) > MAX_PREFERENCE_LOCATION_IDS:
        return f"must be a list of at most {MAX_PREFERENCE_LOCATION_IDS} strings"
    if not all(_is_location_id(item) for item in value):
        return "must be a list of strings"
    return None


def _valid_location_ids(value: list[Any]) -> list[str]:
    return [item for item in value if _is_location_id(item)][:MAX_PREFERENCE_LOCATION_IDS]


def _trigger_number_error(key: str, value: Any) -> str | None:
    """Return why a number of ``_TRIGGER_NUMBER_RANGES`` is invalid, or None when it is valid."""
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return "must be a number"
    low, high = _TRIGGER_NUMBER_RANGES[key]
    return None if low <= value <= high else f"must be between {low} and {high}"


def _notifications_error(value: Any) -> str | None:
    """Return why a ``notifications`` preference value is invalid, or None when it is valid."""
    if not isinstance(value, dict):
        return "Invalid notifications: must be a dictionary"
    for flag in ('enabled', 'permission_asked'):
        if value.get(flag) is not None and not isinstance(value[flag], bool):
            return f"Invalid notifications.{flag}: must be a boolean"
    muted_error = _location_ids_error(value.get('disabled_location_ids'))
    if muted_error:
        return f"Invalid notifications.disabled_location_ids: {muted_error}"
    triggers = value.get('triggers')
    if triggers is None:
        return None
    if not isinstance(triggers, dict):
        return "Invalid notifications.triggers: must be a dictionary"
    for trigger_id in DEFAULT_USER_PREFERENCES['notifications']['triggers']:
        trigger = triggers.get(trigger_id)
        if trigger is None:
            continue
        if not isinstance(trigger, dict):
            return f"Invalid notifications.{trigger_id}: must be a dictionary"
        if trigger.get('enabled') is not None and not isinstance(trigger['enabled'], bool):
            return f"Invalid notifications.{trigger_id}.enabled: must be a boolean"
        for key in _TRIGGER_NUMBER_RANGES:
            error = None if trigger.get(key) is None else _trigger_number_error(key, trigger[key])
            if error:
                return f"Invalid notifications.{trigger_id}.{key}: {error}"
    return None


def _valid_notifications(value: dict[str, Any]) -> dict[str, Any]:
    """The known and valid fields of a ``notifications`` block; the other ones are left out."""
    cleaned: dict[str, Any] = {
        flag: value[flag] for flag in ('enabled', 'permission_asked') if isinstance(value.get(flag), bool)
    }
    if isinstance(value.get('disabled_location_ids'), list):
        cleaned['disabled_location_ids'] = _valid_location_ids(value['disabled_location_ids'])
    triggers = value.get('triggers')
    if isinstance(triggers, dict):
        cleaned['triggers'] = {}
        for trigger_id in DEFAULT_USER_PREFERENCES['notifications']['triggers']:
            trigger = triggers.get(trigger_id)
            if not isinstance(trigger, dict):
                continue
            kept = {'enabled': trigger['enabled']} if isinstance(trigger.get('enabled'), bool) else {}
            for key in _TRIGGER_NUMBER_RANGES:
                if key in trigger and _trigger_number_error(key, trigger[key]) is None:
                    kept[key] = trigger[key]
            cleaned['triggers'][trigger_id] = kept
    return cleaned


def _valid_wizard(value: dict[str, Any]) -> dict[str, Any]:
    """The known and valid fields of a ``wizard`` block."""
    return {flag: value[flag] for flag in ('completed', 'skipped') if isinstance(value.get(flag), bool)}


def _valid_location_block(value: dict[str, Any]) -> dict[str, Any]:
    """The known and valid fields of a ``location`` block (the two pointers may be null)."""
    cleaned: dict[str, Any] = {
        key: _valid_location_ids(value[key])
        for key in ('attributed_location_ids', 'order')
        if isinstance(value.get(key), list)
    }
    for key in ('default_location_id', 'active_location_id'):
        if key in value and (value[key] is None or _is_location_id(value[key])):
            cleaned[key] = value[key]
    return cleaned


_PREFERENCE_BLOCK_CLEANERS: dict[str, Callable[[dict[str, Any]], dict[str, Any]]] = {
    'wizard': _valid_wizard,
    'notifications': _valid_notifications,
    'location': _valid_location_block,
}


def clean_user_preferences(preferences: Any) -> dict[str, Any]:
    """The preferences reduced to the known keys, every value being one the application can read.

    Never raises. A null or invalid value is replaced by its default; inside the ``wizard``,
    ``notifications`` and ``location`` blocks only the invalid field is dropped, so the valid
    ones are kept. A key that is absent stays absent.
    """
    cleaned: dict[str, Any] = {}
    if not isinstance(preferences, dict):
        return cleaned
    for key, default in DEFAULT_USER_PREFERENCES.items():
        if key not in preferences:
            continue
        value = preferences[key]
        clean_block = _PREFERENCE_BLOCK_CLEANERS.get(key)
        if clean_block is not None and isinstance(value, dict):
            value = clean_block(value)
        if value is None or not UserManager.validate_user_preferences({key: value})[0]:
            value = default
        cleaned[key] = copy.deepcopy(value)
    return cleaned


def normalize_account_scope(value: str | None) -> str:
    """Coerce a stored account_scope to a known value.

    Unlike `role`, an unrecognised scope does not invalidate the whole user table:
    a hand-edited account (pre-1.7 users.json, restored backups) must not be able
    to lock everyone out with a typo. It falls back to
    'global', which is also the default for entries that predate the field.
    """
    if value is None:
        return ACCOUNT_SCOPE_GLOBAL
    if value in ALLOWED_ACCOUNT_SCOPES:
        return value
    logger.warning(f"Unknown account_scope {value!r}, falling back to '{ACCOUNT_SCOPE_GLOBAL}'")
    return ACCOUNT_SCOPE_GLOBAL


class User:
    """User model"""

    def __init__(
        self,
        username: str,
        password_hash: str,
        role: str,
        user_id: str | None = None,
        created_at: str | None = None,
        last_login: str | None = None,
        preferences: dict[str, Any] | None = None,
        push_subscriptions: str | list[Any] | None = None,
        account_scope: str | None = None,
        totp_secret: str | None = None,
        totp_enabled: bool = False,
        totp_confirmed_at: str | None = None,
        totp_last_step: int | None = None,
        profile: dict[str, Any] | None = None,
        session_version: str | None = None,
        ended_sessions: dict[str, int] | None = None,
    ):
        self.user_id = user_id or str(uuid.uuid4())
        self.username = username
        self.password_hash = password_hash
        self.role = role
        self.created_at = created_at or datetime.now(UTC).isoformat()
        self.last_login = last_login
        # Deep copy: the nested blocks of the defaults must not be shared between accounts
        self.preferences = (
            preferences.copy() if isinstance(preferences, dict) else copy.deepcopy(DEFAULT_USER_PREFERENCES)
        )
        self.push_subscriptions = push_subscriptions if isinstance(push_subscriptions, list) else []
        self.account_scope = normalize_account_scope(account_scope)
        # Base32 TOTP shared secret. It is persisted as soon as setup starts (with
        # totp_enabled still False) rather than being kept in memory or in the Flask
        # session: the container runs gunicorn with several workers, so a pending
        # secret held in one worker would be missing from the one handling /confirm.
        self.totp_secret = totp_secret if isinstance(totp_secret, str) and totp_secret else None
        self.totp_enabled = bool(totp_enabled) and bool(self.totp_secret)
        self.totp_confirmed_at = totp_confirmed_at
        # The 30-second step of the last code accepted: a code is accepted once
        self.totp_last_step = (
            totp_last_step if isinstance(totp_last_step, int) and not isinstance(totp_last_step, bool) else None
        )
        # How the other members see this user (display name, bio, avatar, Community
        # choices) - see utils/user_identity.py. Normalized on load, never invalid.
        self.profile = user_identity.sanitize_profile(profile)
        # What the sessions of the account are compared with (see utils/account_sessions.py)
        self.session_version = account_sessions.stored_session_version(session_version)
        self.ended_sessions = account_sessions.stored_ended_sessions(ended_sessions)
        # Only set on the copy a change returns, never stored: the version that change found
        self.previous_session_version: str | None = None

    def to_dict(self) -> dict[str, Any]:
        """Convert user to dictionary"""
        return {
            'user_id': self.user_id,
            'username': self.username,
            'password_hash': self.password_hash,
            'role': self.role,
            'created_at': self.created_at,
            'last_login': self.last_login,
            'preferences': self.preferences,
            'push_subscriptions': self.push_subscriptions,
            'account_scope': self.account_scope,
            'totp_secret': self.totp_secret,
            'totp_enabled': self.totp_enabled,
            'totp_confirmed_at': self.totp_confirmed_at,
            'totp_last_step': self.totp_last_step,
            'profile': self.profile,
            'session_version': self.session_version,
            'ended_sessions': self.ended_sessions,
        }

    @staticmethod
    def from_dict(data: dict[str, Any]):
        """Create user from dictionary.

        The 2FA and account-scope keys default to falsy/'global' so entries written by
        an older version load unchanged - no migration script is needed.
        """
        return User(
            user_id=data.get('user_id'),
            username=data['username'],
            password_hash=data['password_hash'],
            role=data['role'],
            created_at=data.get('created_at'),
            last_login=data.get('last_login'),
            preferences=data.get('preferences'),
            push_subscriptions=data.get('push_subscriptions'),
            account_scope=data.get('account_scope'),
            totp_secret=data.get('totp_secret'),
            totp_enabled=data.get('totp_enabled', False),
            totp_confirmed_at=data.get('totp_confirmed_at'),
            totp_last_step=data.get('totp_last_step'),
            profile=data.get('profile'),
            session_version=data.get('session_version'),
            ended_sessions=data.get('ended_sessions'),
        )

    @property
    def display_name(self):
        """The name other members see: the profile display name, else the login name."""
        return user_identity.display_name_of(self)

    def renew_sessions(self) -> None:
        """End every session of the account, wherever it is open.

        The push subscriptions go with them, as they belong to the browsers just signed out: each
        one registers again when somebody signs in there.
        """
        self.session_version = account_sessions.new_session_version()
        self.ended_sessions = {}
        self.push_subscriptions = []

    def end_session(self, session_id: str) -> None:
        """End one session: its cookie, or a copy of it, is no longer accepted, and the browser it was
        opened in no longer gets the notifications of the account."""
        self.push_subscriptions = without_session(self.push_subscriptions, session_id)
        ended = account_sessions.with_ended_session(self.ended_sessions, session_id)
        if ended is None:
            logger.warning(f"Too many signed-out sessions kept for {self.username}: ending all its sessions")
            self.renew_sessions()
        else:
            self.ended_sessions = ended

    def changed_from(self, session_version: str) -> User:
        """A copy of the account as the change being made leaves it, for ``account_sessions.keep_open``.

        Taken under the write lock: the account itself may already carry the next change.
        """
        changed = copy.copy(self)
        changed.previous_session_version = session_version
        return changed

    def check_password(self, password: str):
        """Check if password matches"""
        return check_password_hash(self.password_hash, password)

    def get_totp_uri(self, issuer: str = TOTP_ISSUER):
        """Return the otpauth:// provisioning URI for this user's current secret."""
        if not self.totp_secret:
            raise ValueError("No TOTP secret set for this user")
        return TOTP(self.totp_secret).provisioning_uri(name=self.username, issuer_name=issuer)

    def _totp_step(self, code: str) -> int | None:
        """The 30-second step whose code ``code`` is (clock-drift tolerant), None when it is not valid now."""
        if not self.totp_secret or not code:
            return None
        try:
            return TOTP(self.totp_secret).verify_and_get_timecode(str(code).strip(), valid_window=TOTP_VALID_WINDOW)
        except OTPVerificationError:
            return None
        except Exception as e:
            logger.warning(f"TOTP verification error for user {self.username}: {e}")
            return None

    def verify_totp(self, code: str) -> bool:
        """Check a 6-digit TOTP code against this user's secret. It may have been used already."""
        return self._totp_step(code) is not None

    def spend_totp_code(self, code: str) -> bool:
        """Accept a code, once: False when it is not valid, or not newer than the last one accepted.

        The caller saves the account, in the write transaction that read it.
        """
        step = self._totp_step(code)
        if step is None or not self.totp_secret:
            return False
        last = self.totp_last_step
        # A step still out of reach was stored before the clock of the server was set back. It says
        # nothing about this code, and would refuse all of them until that time.
        newest_possible = TOTP(self.totp_secret).timecode(time.time()) + TOTP_VALID_WINDOW
        if last is not None and step <= last <= newest_possible:
            return False
        self.totp_last_step = step
        return True

    def is_local_account(self) -> bool:
        """Check if this account may only sign in from a trusted network"""
        return self.account_scope == ACCOUNT_SCOPE_LOCAL

    def is_admin(self) -> bool:
        """Check if user is admin"""
        return self.role == ROLE_ADMIN

    def is_user(self) -> bool:
        """Check if user is a regular user"""
        return self.role == ROLE_USER

    def can_write(self) -> bool:
        """Check if this account may change its own records (every role but read-only)"""
        return self.is_admin() or self.is_user()

    def is_using_default_password(self) -> bool:
        """Check if user is still using default password, whatever the account is called now"""
        # A scrypt check costs about 50 ms of CPU and every page load asks (auth status); the
        # answer only changes with the hash, and a new password always gets a new salted hash.
        cached = _default_password_checks.get(self.password_hash)
        if cached is None:
            cached = _default_password_checks.put(
                self.password_hash, check_password_hash(self.password_hash, DEFAULT_ADMIN_PASSWORD)
            )
        return cached


def username_key(username: str) -> str:
    """What identifies an account name: names are compared without regard to case."""
    return username.casefold()


def _same_username(first: str | None, second: str):
    """True when two account names are one ("Emeric" and "emeric")."""
    return isinstance(first, str) and isinstance(second, str) and username_key(first) == username_key(second)


def _astrodex_picture_filenames(user_id: str) -> set[Any]:
    """Safe file names of the user's own Astrodex pictures (empty on any read error).

    A picture whose file belongs to another account is left out: it must outlive this one.
    """
    filenames = set()
    try:
        from observation.astrodex import load_user_astrodex, owns_picture_file

        for item in load_user_astrodex(user_id).get("items", []):
            for picture in item.get("pictures", []) if isinstance(item, dict) else []:
                filename = picture.get("filename") if isinstance(picture, dict) else None
                if not filename or not re.match(r"^[a-zA-Z0-9_.-]+$", filename):
                    continue
                if owns_picture_file(user_id, filename):
                    filenames.add(filename)
    except Exception as read_error:
        logger.warning(f"Failed to read astrodex for cleanup: {read_error}")
    return filenames


def _disconnect_screens(user_id: str) -> None:
    """Remove the MyAstroDisplay screens of an account: their tokens work without a session."""
    from connectors import myastrodisplay_devices  # lazy: utils must import without the connectors

    myastrodisplay_devices.revoke_all_devices(user_id)


def _canonical_user(user: User):
    """Stable JSON of a User, to tell which users changed since they were loaded."""
    return json.dumps(user.to_dict(), sort_keys=True, ensure_ascii=False, default=str)


def _serialized_users_write[**P, R](
    method: Callable[Concatenate[UserManager, P], R],
) -> Callable[Concatenate[UserManager, P], R]:
    """Run a UserManager mutator inside one users write transaction.

    Every gunicorn worker keeps its own copy of the user table, so
    reload -> modify -> save must not interleave with another worker's save,
    or one of the two changes is silently reverted.
    """

    @wraps(method)
    def wrapper(self: UserManager, *args: P.args, **kwargs: P.kwargs) -> R:
        with self._exclusive_write():
            return method(self, *args, **kwargs)

    return wrapper


class UserManager:
    """Manages user storage and operations.

    Accounts live in the ``users`` table (see ``db/users_store.py``). Each process keeps
    them in ``self.users`` and reloads when the store revision moves, i.e. when another
    gunicorn worker saved.
    """

    def __init__(self):
        self.users = {}
        self._users_revision = None
        # Canonical JSON of each user as last loaded/saved: save_users() writes only the
        # users that differ, so a save never reverts another worker's change to someone else.
        self._snapshot = {}
        self._write_mutex = threading.RLock()
        self.load_users()

    @contextmanager
    def _exclusive_write(self):
        """Serialize users-table writes across threads and gunicorn workers (reentrant).

        The database transaction (BEGIN IMMEDIATE) excludes the other workers; the
        RLock keeps this worker's threads from interleaving on ``self.users``.

        When anything fails, the database rolls back but ``self.users`` may already hold the
        change: the accounts are read again on the next access. Otherwise that change would
        be shown as saved, and would fail or join every later save, sign-ins included.
        """
        with self._write_mutex:
            try:
                with db_transaction():
                    yield
            except BaseException:
                self.invalidate_cache()
                raise

    def modify_user[T](self, user_id: str, mutate: Callable[[User], T]) -> T | None:
        """Apply ``mutate(user)`` to the freshest copy of one user and save, atomically across workers.

        For callers outside this class that change a user they looked up
        earlier: that object may predate another worker's save, and saving
        the table it belongs to would revert that save. Returns ``mutate``'s
        result, or None (without saving) when the user no longer exists.
        """
        with self._exclusive_write():
            self._reload_users_if_changed()
            user = self.users.get(user_id)
            if user is None:
                return None
            result = mutate(user)
            self.save_users()
            return result

    def load_users(self):
        """Load every account from the database."""
        try:
            revision = users_store.users_revision()
            data = {key: self._readable_record(record) for key, record in users_store.get_all_users().items()}
            is_valid, error_msg = self.validate_users_json_data(data)
            if not is_valid:
                raise ValueError(f"Invalid users data: {error_msg}")
            self.users = {key: User.from_dict(user_data) for key, user_data in data.items()}
            self._snapshot = {key: _canonical_user(user) for key, user in self.users.items()}
            self._users_revision = revision
            logger.debug(f"Loaded {len(self.users)} users from the database")
        except Exception as e:
            logger.error(f"Error loading users: {e}")
            self.users = {}
            self._snapshot = {}
            self._users_revision = None
            return
        if not self.users:
            self._create_default_admin_if_allowed()

    @staticmethod
    def _readable_record(record: dict[str, Any]) -> dict[str, Any]:
        """A stored account whose malformed preferences and push subscriptions are repaired.

        One such account must not make the load fail, which would sign everybody out, nor
        break what goes through every account (notifications, location administration). The
        repaired values are written with the next change of that account.
        """
        preferences = record.get('preferences')
        return {
            **record,
            'preferences': clean_user_preferences(preferences) if isinstance(preferences, dict) else None,
            'push_subscriptions': stored_subscriptions(record.get('push_subscriptions')),
        }

    def _create_default_admin_if_allowed(self):
        """First start: create admin/admin, unless pre-1.7 accounts are still waiting to be imported."""
        if db_bootstrap.is_maintenance() or legacy_users_file_pending(db_data_dir()):
            logger.error("No account in the database while users.json is not imported yet; not creating admin")
            return
        logger.info("No users in the database, starting fresh")
        self.ensure_default_admin()

    def _reload_users_if_changed(self):
        """Reload users when another worker saved (multi-worker sync), or after a failed save."""
        try:
            if self._is_cache_stale():
                # The lock of the writers: replacing self.users under a thread that is changing an
                # account would lose that change. Checked again, another thread may have reloaded.
                with self._write_mutex:
                    if self._is_cache_stale():
                        self.load_users()
        except Exception as e:
            logger.warning(f"Failed to check users freshness: {e}")

    def _is_cache_stale(self) -> bool:
        return self._users_revision is None or users_store.users_revision() != self._users_revision

    def invalidate_cache(self):
        """Force a reload on next access (a save failed, or the database was replaced)."""
        self._users_revision = None

    @_serialized_users_write
    def save_users(self):
        """Write the users that changed since they were loaded (validated first).

        Never deletes a row: an account is removed only by delete_user(), because the
        foreign keys remove all of its documents with it.
        """
        data = {user_id: user.to_dict() for user_id, user in self.users.items()}
        is_valid, error_msg = self.validate_users_json_data(data)
        if not is_valid:
            logger.error(f"Error saving users: {error_msg}")
            raise ValueError(f"users validation failed: {error_msg}")

        canonical = {user_id: _canonical_user(user) for user_id, user in self.users.items()}
        changed = [data[user_id] for user_id, value in canonical.items() if self._snapshot.get(user_id) != value]
        if changed:
            users_store.upsert_users(changed)
            self._users_revision = users_store.users_revision()
        self._snapshot = canonical
        logger.debug(f"Saved {len(changed)} changed user(s)")

    @staticmethod
    def validate_users_json_data(data: list[Any] | dict[str, Any]):
        """Validate in-memory users JSON structure."""
        if not isinstance(data, dict):
            return False, "JSON root must be a dictionary"

        for user_id, user_data in data.items():
            if not isinstance(user_id, str) or not user_id:
                return False, "Each user id key must be a non-empty string"

            if not isinstance(user_data, dict):
                return False, f"User {user_id} data must be a dictionary"

            required_fields = ['user_id', 'username', 'password_hash', 'role', 'created_at']
            missing_fields = [field for field in required_fields if field not in user_data]
            if missing_fields:
                return False, f"User {user_id} missing fields: {', '.join(missing_fields)}"

            if user_data.get('user_id') != user_id:
                return False, f"User {user_id} contains mismatched user_id"

            role = user_data.get('role')
            if role not in [ROLE_ADMIN, ROLE_USER, ROLE_READ_ONLY]:
                return False, f"User {user_id} has invalid role: {role}"

            preferences = user_data.get('preferences')
            if preferences is not None:
                if not isinstance(preferences, dict):
                    return False, f"User {user_id} preferences must be a dictionary"
                # The nested blocks are repaired field by field when an account loads
                checked = {key: value for key, value in preferences.items() if key not in _PREFERENCE_BLOCK_CLEANERS}
                is_valid_prefs, prefs_error = UserManager.validate_user_preferences(checked)
                if not is_valid_prefs:
                    return False, f"User {user_id} invalid preferences: {prefs_error}"

        return True, ""

    @staticmethod
    def validate_user_preferences(preferences: dict[str, Any]):
        """Validate user preference payload for allowed keys and values.

        A null value means "back to the default" and is valid. Unknown keys are not an error
        either (a page from another version may still be open): clean_user_preferences() drops
        them before anything is stored.
        """
        if not isinstance(preferences, dict):
            return False, "Preferences must be a dictionary"

        startup_main_tab = preferences.get('startup_main_tab')
        if startup_main_tab is not None and not _is_choice(startup_main_tab, ALLOWED_STARTUP_MAIN_TABS):
            return False, f"Invalid startup_main_tab: {startup_main_tab}"

        startup_subtab = preferences.get('startup_subtab')
        if startup_subtab is not None and not _is_choice(
            startup_subtab, ALLOWED_STARTUP_SUBTABS | _LEGACY_STARTUP_SUBTABS
        ):
            return False, f"Invalid startup_subtab: {startup_subtab}"

        time_format = preferences.get('time_format')
        if time_format is not None and not _is_choice(time_format, ALLOWED_TIME_FORMATS):
            return False, f"Invalid time_format: {time_format}"

        density = preferences.get('density')
        if density is not None and not _is_choice(density, ALLOWED_DENSITY_MODES):
            return False, f"Invalid density: {density}"

        theme_mode = preferences.get('theme_mode')
        if theme_mode is not None and not _is_choice(theme_mode, ALLOWED_THEME_MODES):
            return False, f"Invalid theme_mode: {theme_mode}"

        notifications = preferences.get('notifications')
        if notifications is not None:
            notifications_error = _notifications_error(notifications)
            if notifications_error:
                return False, notifications_error

        first_day_of_week = preferences.get('first_day_of_week')
        if first_day_of_week is not None and not _is_choice(first_day_of_week, ALLOWED_FIRST_DAY_OF_WEEK):
            return False, f"Invalid first_day_of_week: {first_day_of_week}"

        language = preferences.get('language')
        if language is not None and not _is_choice(language, ALLOWED_LANGUAGES):
            return False, f"Invalid language: {language}"

        experience_level = preferences.get('experience_level')
        if experience_level is not None and not _is_choice(experience_level, ALLOWED_EXPERIENCE_LEVELS):
            return False, f"Invalid experience_level: {experience_level}"

        beginner_catalog_enabled = preferences.get('beginner_catalog_enabled')
        if beginner_catalog_enabled is not None and not isinstance(beginner_catalog_enabled, bool):
            return False, "Invalid beginner_catalog_enabled: must be a boolean"

        recommendations_enabled = preferences.get('recommendations_enabled')
        if recommendations_enabled is not None and not isinstance(recommendations_enabled, bool):
            return False, "Invalid recommendations_enabled: must be a boolean"

        mqtt_publish_enabled = preferences.get('mqtt_publish_enabled')
        if mqtt_publish_enabled is not None and not isinstance(mqtt_publish_enabled, bool):
            return False, "Invalid mqtt_publish_enabled: must be a boolean"

        achievements_enabled = preferences.get('achievements_enabled')
        if achievements_enabled is not None and not isinstance(achievements_enabled, bool):
            return False, "Invalid achievements_enabled: must be a boolean"

        achievements_seen = preferences.get('achievements_seen')
        if achievements_seen is not None:
            if not isinstance(achievements_seen, list) or len(achievements_seen) > MAX_ACHIEVEMENTS_SEEN:
                return False, "Invalid achievements_seen: must be a list of badge ids"
            if not all(is_storable_text(badge_id) and 0 < len(badge_id) <= 64 for badge_id in achievements_seen):
                return False, "Invalid achievements_seen: must be a list of badge ids"

        year_review_dismissed = preferences.get('year_review_dismissed')
        if year_review_dismissed is not None and (
            not isinstance(year_review_dismissed, int)
            or isinstance(year_review_dismissed, bool)
            or not 1900 <= year_review_dismissed <= 2200
        ):
            return False, "Invalid year_review_dismissed: must be a year"

        wizard = preferences.get('wizard')
        if wizard is not None:
            if not isinstance(wizard, dict):
                return False, "Invalid wizard: must be a dictionary"
            completed = wizard.get('completed')
            if completed is not None and not isinstance(completed, bool):
                return False, "Invalid wizard: completed must be a boolean"
            skipped = wizard.get('skipped')
            if skipped is not None and not isinstance(skipped, bool):
                return False, "Invalid wizard: skipped must be a boolean"

        dso_saved_views = preferences.get('dso_saved_views')
        if dso_saved_views is not None:
            views_error = validate_dso_saved_views(dso_saved_views)
            if views_error:
                return False, f"Invalid dso_saved_views: {views_error}"

        location = preferences.get('location')
        if location is not None:
            if not isinstance(location, dict):
                return False, "Invalid location: must be a dictionary"
            for list_key in ('attributed_location_ids', 'order'):
                ids_error = _location_ids_error(location.get(list_key))
                if ids_error:
                    return False, f"Invalid location.{list_key}: {ids_error}"
            for id_key in ('default_location_id', 'active_location_id'):
                value = location.get(id_key)
                if value is not None and not _is_location_id(value):
                    return False, f"Invalid location.{id_key}: must be a string or null"

        return True, ""

    @staticmethod
    def sanitize_user_preferences(preferences: dict[str, Any] | None) -> dict[str, Any]:
        """Merge a partial preferences payload into defaults.

        Deep-copies the defaults so nested blocks (notifications, wizard,
        location) are never shared by reference across users - a user missing
        a nested block must not receive a mutable alias of the module-level
        default dict.
        """
        merged = copy.deepcopy(DEFAULT_USER_PREFERENCES)
        merged.update(clean_user_preferences(preferences))
        moved = _MOVED_STARTUP_SUBTABS.get((str(merged.get('startup_main_tab')), str(merged.get('startup_subtab'))))
        if moved:
            merged['startup_main_tab'], merged['startup_subtab'] = moved
        return merged

    @_serialized_users_write
    def ensure_default_admin(self):
        """Ensure default admin user exists"""
        # Another worker may have created it while this one waited for the lock
        self._reload_users_if_changed()
        # Check by username, not by key
        if not self.get_user_by_username(DEFAULT_ADMIN_USERNAME):
            logger.info("Creating default admin user")
            self.create_user(DEFAULT_ADMIN_USERNAME, DEFAULT_ADMIN_PASSWORD, ROLE_ADMIN)

    @staticmethod
    def _all_location_ids() -> list[Any]:
        """Every currently configured location id (lazy import: avoids a
        module-load-time cycle with repo_config.py, which itself lazily
        imports auth.user_manager in get_scheduler_locations et al)."""
        try:
            from utils.repo_config import get_all_locations, load_config

            return [loc["id"] for loc in get_all_locations(load_config()) if loc.get("id")]
        except Exception:
            return []

    def create_user(self, username: str, password: str, role: str, account_scope: str | None = None):
        """Create a new user.

        The password is hashed before the users write transaction opens: scrypt is the
        slow step, and holding the database write lock through it stalls every other
        worker's writes on a small CPU. The username is checked again under the lock.
        """
        self._reload_users_if_changed()
        self._check_new_user(username, role, account_scope)
        password_hash = generate_password_hash(password)
        return self._insert_new_user(username, password_hash, role, account_scope)

    def _check_new_user(self, username: str, role: str, account_scope: str | None):
        """Raise ValueError when an account cannot be created with these values."""
        if self._username_taken(username):
            raise ValueError(f"User {username} already exists")
        self._check_not_a_display_name(username)
        self._check_not_a_public_address(username)

        if role not in [ROLE_ADMIN, ROLE_USER, ROLE_READ_ONLY]:
            raise ValueError(f"Invalid role: {role}")

        if account_scope is not None and account_scope not in ALLOWED_ACCOUNT_SCOPES:
            raise ValueError(f"Invalid account scope: {account_scope}")

    @_serialized_users_write
    def _insert_new_user(self, username: str, password_hash: str, role: str, account_scope: str | None):
        """Store a new account whose password is already hashed (inside the users write transaction)."""
        # Another worker may have taken the name since create_user() checked it
        self._reload_users_if_changed()
        self._check_new_user(username, role, account_scope)

        user = User(
            username=username,
            password_hash=password_hash,
            role=role,
            account_scope=account_scope,
        )

        # New users are attributed to every existing location by default - an
        # admin can manually exclude specific ones afterward. Saves having to
        # re-attribute each location by hand on larger installs.
        location_ids = self._all_location_ids()
        if location_ids:
            block = self._get_location_prefs_block(user)
            block['attributed_location_ids'] = location_ids
            user.preferences = self.sanitize_user_preferences(user.preferences)
            user.preferences['location'] = block

        self.users[user.user_id] = user
        self.save_users()
        logger.info(f"Created user {username} (ID: {user.user_id}) with role {role}")
        return user

    def get_user_by_username(self, username: str):
        """Get user by username, ignoring case.

        An exact match wins: accounts created before names were case-insensitive may
        differ only by case, and each keeps answering to its own spelling. A name that
        matches several of them only by case finds none.
        """
        self._reload_users_if_changed()
        for user in self.users.values():
            if user.username == username:
                return user
        matches = [user for user in self.users.values() if _same_username(user.username, username)]
        return matches[0] if len(matches) == 1 else None

    def _username_taken(self, username: str, exclude_user_id: str | None = None):
        """True when another account already uses ``username``, whatever its case."""
        return any(
            _same_username(user.username, username) for user in self.users.values() if user.user_id != exclude_user_id
        )

    def _check_not_a_display_name(self, username: str, exclude_user_id: str | None = None):
        """Raise ValueError when ``username`` reads like the display name of another member.

        Members without a display name are shown by their login name: both would appear as one.
        """
        key = user_identity.name_key(username)
        for user in self.users.values():
            if user.user_id == exclude_user_id:
                continue
            if key and key == user_identity.name_key(user.profile.get('display_name')):
                raise ValueError(f"Name {username} is the display name of another member")

    def _check_not_a_public_address(self, username: str):
        """Raise ValueError when ``username`` reads like the address of a public page, anybody's.

        The other half of ``_check_public_slug``: that address would give a login name away.
        """
        for user in self.users.values():
            slug = user_identity.sanitize_profile(user.profile)['public_page']['slug']
            if slug and user_identity.reads_like(slug, username):
                raise ValueError(f"Name {username} is the address of a public page")

    def get_user_by_id(self, user_id: str):
        """Get user by UUID"""
        self._reload_users_if_changed()
        return self.users.get(user_id)

    def get_user(self, username: str):
        """Get user by username (for backwards compatibility)"""
        return self.get_user_by_username(username)

    @_serialized_users_write
    def update_user(
        self,
        user_id: str,
        username: str | None = None,
        password: str | None = None,
        role: str | None = None,
        account_scope: str | None = None,
    ):
        """Update user username, password, role and/or account scope.

        A new password, a new name and a limit to the trusted networks end the sessions of the
        account; a new role applies to them at once. Returns a copy of the account.
        """
        self._reload_users_if_changed()
        user = self.get_user_by_id(user_id)
        if not user:
            raise ValueError(f"User with ID {user_id} not found")
        previous_session_version = user.session_version
        end_sessions = False

        # If changing username, check for conflicts
        if username and username != user.username:
            if self._username_taken(username, exclude_user_id=user_id):
                raise ValueError(f"Username {username} already taken")
            self._check_not_a_display_name(username, exclude_user_id=user_id)
            self._check_not_a_public_address(username)
            logger.info(f"Changing username from {user.username} to {username}")
            user.username = username
            end_sessions = True

        if password:
            user.password_hash = generate_password_hash(password)
            _disconnect_screens(user_id)
            end_sessions = True

        if role:
            if role not in [ROLE_ADMIN, ROLE_USER, ROLE_READ_ONLY]:
                raise ValueError(f"Invalid role: {role}")
            user.role = role

        if account_scope:
            if account_scope not in ALLOWED_ACCOUNT_SCOPES:
                raise ValueError(f"Invalid account scope: {account_scope}")
            if account_scope == ACCOUNT_SCOPE_LOCAL and not user.is_local_account():
                end_sessions = True  # they may have been opened from anywhere
            user.account_scope = account_scope

        if end_sessions:
            user.renew_sessions()
        self.save_users()
        logger.info(f"Updated user {user.username} (ID: {user_id}){', sessions ended' if end_sessions else ''}")
        return user.changed_from(previous_session_version)

    def end_session(self, user_id: str, session_id: str) -> None:
        """Sign one session out for good (nothing to do when the account no longer exists)."""
        self.modify_user(user_id, lambda user: user.end_session(session_id))

    @_serialized_users_write
    def register_push_subscription(self, user_id: str, subscription: dict[str, Any], renewal: bool = False) -> bool:
        """Send the notifications of an account to the browser the current session is open in.

        That browser may have had the ones of another account, when its member did not sign out:
        they stop. ``renewal`` is for a subscription the browser replaced on its own, with nobody
        there to ask: it only takes the place of the one this session had. Returns False when nothing was
        registered, the sessions of the account having ended while this request waited for example.
        """
        self._reload_users_if_changed()
        user = self.users.get(user_id)
        session_id = account_sessions.session_id()
        if user is None or session_id is None or not account_sessions.is_open_for(user):
            return False
        if renewal and not any(known.get('session_id') == session_id for known in user.push_subscriptions):
            return False
        self._remove_push_endpoint(subscription['endpoint'], but_from=user)
        user.push_subscriptions = with_subscription(user.push_subscriptions, subscription, session_id)
        self.save_users()
        return True

    @_serialized_users_write
    def forget_push_endpoint(self, endpoint: str) -> bool:
        """Stop sending notifications to a browser, whichever account they were from. False when there were none."""
        self._reload_users_if_changed()
        found = self._remove_push_endpoint(endpoint)
        if found:
            self.save_users()
        return found

    def _remove_push_endpoint(self, endpoint: str, but_from: User | None = None) -> bool:
        found = False
        for user in self.users.values():
            kept = without_endpoint(user.push_subscriptions, endpoint)
            if user is not but_from and len(kept) != len(user.push_subscriptions):
                user.push_subscriptions = kept
                found = True
        return found

    @_serialized_users_write
    def tighten_sign_in(self, concerns: Callable[[User], bool], save_policy: Callable[[], None]) -> dict[str, User]:
        """Save a stricter sign-in policy and end the sessions of the accounts it ``concerns``.

        In one transaction, so that no sign-in accepted under the previous policy outlives it.
        Returns a copy of these accounts, by id.
        """
        self._reload_users_if_changed()
        changed: dict[str, User] = {}
        for user_id, user in self.users.items():
            if concerns(user):
                previous_session_version = user.session_version
                user.renew_sessions()
                changed[user_id] = user.changed_from(previous_session_version)
        self.save_users()
        save_policy()
        if changed:
            logger.info(f"Stricter sign-in policy: sessions ended for {len(changed)} account(s)")
        return changed

    # ------------------------------------------------------------------
    # Two-factor authentication (TOTP) - per-user secret lifecycle
    # ------------------------------------------------------------------

    @_serialized_users_write
    def start_totp_setup(self, user_id: str, password: str):
        """Generate and persist a fresh, unconfirmed TOTP secret for a user.

        *password* re-authenticates: a second factor bound from a session left open would lock the
        owner out of the account.

        Restarting setup always regenerates the secret, so an abandoned enrollment
        never leaves a usable secret behind. The user stays without 2FA until
        confirm_totp_setup() succeeds.

        Raises ValueError when 2FA is already active: regenerating the secret would
        silently turn it off with no re-authentication, bypassing the password check
        disable_totp() requires. An already-enrolled user must disable first.
        """
        self._reload_users_if_changed()
        user = self.get_user_by_id(user_id)
        if not user:
            raise ValueError("User not found")

        if user.totp_enabled:
            raise ValueError("Two-factor authentication is already enabled")

        if not user.check_password(password):
            raise ValueError("Current password is incorrect")

        user.totp_secret = pyotp.random_base32()
        user.totp_enabled = False
        user.totp_confirmed_at = None
        user.totp_last_step = None
        self.save_users()
        logger.info(f"Started 2FA setup for user {user.username} (ID: {user_id})")
        return user

    @_serialized_users_write
    def confirm_totp_setup(self, user_id: str, code: str):
        """Activate 2FA for a user once they prove they can generate a valid code.

        Ends the sessions of the account, which were opened with the password alone. Returns a copy
        of the account.
        """
        self._reload_users_if_changed()
        user = self.get_user_by_id(user_id)
        if not user:
            raise ValueError("User not found")

        if not user.totp_secret:
            raise ValueError("Two-factor setup has not been started")

        if not user.spend_totp_code(code):
            raise ValueError("Invalid two-factor code")

        previous_session_version = user.session_version
        user.totp_enabled = True
        user.totp_confirmed_at = datetime.now(UTC).isoformat()
        user.renew_sessions()
        self.save_users()
        logger.info(f"2FA confirmed and enabled for user {user.username} (ID: {user_id})")
        return user.changed_from(previous_session_version)

    def accept_totp_code(self, pending: User, code: str) -> User | None:
        """Accept a two-factor code for the sign-in of ``pending``, the account its password was checked on.

        None when the code was accepted before, or when the account changed since. Decided in the write
        transaction: of two sign-ins sending the same code at once, one is accepted. Returns a copy of
        the account.
        """

        def _accept(stored: User) -> User | None:
            if not stored.totp_enabled or stored.session_version != pending.session_version:
                return None
            return copy.copy(stored) if stored.spend_totp_code(code) else None

        return self.modify_user(pending.user_id, _accept)

    @_serialized_users_write
    def disable_totp(self, user_id: str, password: str | None = None):
        """Clear a user's 2FA state.

        *password* re-authenticates the self-service path. Admin-driven removal
        (a lost authenticator) passes None: admin authority is the check there.
        """
        self._reload_users_if_changed()
        user = self.get_user_by_id(user_id)
        if not user:
            raise ValueError("User not found")

        if password is not None and not user.check_password(password):
            raise ValueError("Current password is incorrect")

        user.totp_secret = None
        user.totp_enabled = False
        user.totp_confirmed_at = None
        user.totp_last_step = None
        self.save_users()
        logger.info(f"2FA disabled for user {user.username} (ID: {user_id})")
        return user

    @_serialized_users_write
    def change_own_password(self, user_id: str, current_password: str, new_password: str):
        """Change password for the authenticated user after verifying current password.

        Ends the sessions of the account and disconnects its screens. Returns a copy of the account.
        """
        self._reload_users_if_changed()

        user = self.get_user_by_id(user_id)
        if not user:
            raise ValueError("User not found")

        if not user.check_password(current_password):
            raise ValueError("Current password is incorrect")

        if len(new_password) < 6:
            raise ValueError("New password must be at least 6 characters")

        if user.check_password(new_password):
            raise ValueError("New password must be different from current password")

        previous_session_version = user.session_version
        user.password_hash = generate_password_hash(new_password)
        user.renew_sessions()
        _disconnect_screens(user_id)
        self.save_users()
        logger.info(f"Password changed for user {user.username} (ID: {user_id})")
        return user.changed_from(previous_session_version)

    @_serialized_users_write
    def get_user_preferences(self, user_id: str) -> dict[str, Any]:
        """Return effective preferences for a given user."""
        self._reload_users_if_changed()
        user = self.get_user_by_id(user_id)
        if not user:
            raise ValueError("User not found")

        effective = self.sanitize_user_preferences(user.preferences)
        if effective != user.preferences:
            user.preferences = effective
            self.save_users()

        return effective.copy()

    @_serialized_users_write
    def update_user_preferences(self, user_id: str, preferences: str | dict[str, Any]) -> dict[str, Any]:
        """Update preferences for a given user with validation."""
        self._reload_users_if_changed()
        user = self.get_user_by_id(user_id)
        if not user:
            raise ValueError("User not found")

        if not isinstance(preferences, dict):
            raise ValueError("Preferences payload must be a dictionary")

        is_valid, error_msg = self.validate_user_preferences(preferences)
        if not is_valid:
            raise ValueError(error_msg)

        current_preferences = self.sanitize_user_preferences(user.preferences)
        chosen = clean_user_preferences(preferences)
        if 'location' in chosen:
            chosen['location'] = self._own_location_choices(user, chosen['location'])
        current_preferences.update(chosen)

        # Validate merged preferences as well.
        is_valid_merged, merged_error = self.validate_user_preferences(current_preferences)
        if not is_valid_merged:
            raise ValueError(merged_error)

        user.preferences = current_preferences
        self.save_users()

        logger.info(f"Updated preferences for user {user.username} (ID: {user_id})")
        return user.preferences.copy()

    # ------------------------------------------------------------------
    # Multi-location profiles (v1.2) - per-user location preference helpers
    # ------------------------------------------------------------------

    def _get_location_prefs_block(self, user: User) -> dict[str, Any]:
        """Return a normalized, mutable copy of a user's location prefs block."""
        import copy as _copy

        block = user.preferences.get('location')
        if not isinstance(block, dict):
            block = {}
        normalized = _copy.deepcopy(DEFAULT_USER_PREFERENCES['location'])
        for key in normalized:
            if key in block:
                normalized[key] = _copy.deepcopy(block[key])
        return normalized

    def _own_location_choices(self, user: User, chosen: dict[str, Any]) -> dict[str, Any]:
        """The user's location block with the choices they may make themselves.

        Which locations an account can use is decided by the administrators
        (:meth:`set_location_attribution`): that list stays as stored, and the default, the
        active one and the display order only take locations of it.
        """
        from utils.repo_config import get_locations_for_user, load_config  # lazy: repo_config imports this module

        accessible_ids = {loc['id'] for loc in get_locations_for_user(load_config(), user)}
        block = self._get_location_prefs_block(user)
        for key in ('default_location_id', 'active_location_id'):
            if key in chosen and (chosen[key] is None or chosen[key] in accessible_ids):
                block[key] = chosen[key]
        if 'order' in chosen:
            block['order'] = [lid for lid in chosen['order'] if lid in accessible_ids]
        return block

    @_serialized_users_write
    def set_user_location_prefs(self, user_id: str, **updates: Any) -> dict[str, Any]:
        """Partially update a user's preferences.location block (validated keys only)."""
        self._reload_users_if_changed()
        user = self.get_user_by_id(user_id)
        if not user:
            raise ValueError("User not found")

        block = self._get_location_prefs_block(user)
        for key, value in updates.items():
            if key not in block:
                raise ValueError(f"Unknown location preference: {key}")
            block[key] = value

        is_valid, error_msg = self.validate_user_preferences({'location': block})
        if not is_valid:
            raise ValueError(error_msg)

        user.preferences = self.sanitize_user_preferences(user.preferences)
        user.preferences['location'] = block
        self.save_users()
        logger.info(f"Updated location preferences for user {user.username} (ID: {user_id})")
        return block

    @_serialized_users_write
    def set_location_attribution(self, location_id: str, user_ids: list[Any]):
        """Attach *location_id* to exactly the users in *user_ids* (detach from others).

        Admin-controlled many-to-many: a location can be attributed to several
        users and a user can hold several locations.
        """
        self._reload_users_if_changed()
        target_ids = {str(uid) for uid in user_ids}
        changed = False
        for uid, user in self.users.items():
            block = self._get_location_prefs_block(user)
            attributed = list(block['attributed_location_ids'])
            has_it = location_id in attributed
            if uid in target_ids and not has_it:
                attributed.append(location_id)
            elif uid not in target_ids and has_it:
                attributed.remove(location_id)
            else:
                continue
            block['attributed_location_ids'] = attributed
            # Keep order list consistent with attribution
            block['order'] = [lid for lid in block['order'] if lid in attributed]
            user.preferences = self.sanitize_user_preferences(user.preferences)
            user.preferences['location'] = block
            changed = True
        if changed:
            self.save_users()
            logger.info(f"Attribution updated for location {location_id}: {len(target_ids)} user(s)")
        return changed

    @_serialized_users_write
    def cleanup_location_references(self, location_id: str, fallback_location_id: str | None):
        """Eagerly remove a deleted preset from every user's location prefs.

        default/active pointers that referenced the deleted preset are reset to
        the install default (*fallback_location_id*) so users don't silently
        lose a preference without a consistent replacement.
        """
        self._reload_users_if_changed()
        changed = False
        for user in self.users.values():
            block = self._get_location_prefs_block(user)
            touched = False
            if location_id in block['attributed_location_ids']:
                block['attributed_location_ids'] = [
                    lid for lid in block['attributed_location_ids'] if lid != location_id
                ]
                touched = True
            if location_id in block['order']:
                block['order'] = [lid for lid in block['order'] if lid != location_id]
                touched = True
            for pointer in ('default_location_id', 'active_location_id'):
                if block[pointer] == location_id:
                    block[pointer] = fallback_location_id
                    touched = True
            if touched:
                user.preferences = self.sanitize_user_preferences(user.preferences)
                user.preferences['location'] = block
                changed = True
        if changed:
            self.save_users()
            logger.info(f"Cleaned location {location_id} references from user preferences")
        return changed

    @_serialized_users_write
    def reset_active_location_on_login(self, user_id: str):
        """On fresh login, reset active_location_id to default_location_id.

        This is the mechanism behind "the default location is what's shown when
        the user connects": a mid-session switch never outlives the session.
        """
        user = self.get_user_by_id(user_id)
        if not user:
            return
        block = self._get_location_prefs_block(user)
        if block['default_location_id'] and block['active_location_id'] != block['default_location_id']:
            block['active_location_id'] = block['default_location_id']
            user.preferences = self.sanitize_user_preferences(user.preferences)
            user.preferences['location'] = block
            self.save_users()
            logger.debug(f"Reset active location to default for user {user.username}")

    @_serialized_users_write
    def delete_user(self, user_id: str, current_user_id: str | None = None):
        """Delete a user, every document and every file they own (right to erasure)"""

        self._reload_users_if_changed()

        user_id = str(user_id)

        user = self.get_user_by_id(user_id)
        if not user:
            raise ValueError(f"User with ID {user_id} not found")

        # Prevent deleting your own account
        if current_user_id and str(current_user_id) == user_id:
            raise ValueError("Cannot delete your own account")

        username = user.username

        # Picture file names must be read before the documents go with the account
        image_filenames = _astrodex_picture_filenames(user_id)

        # Remove the row and every document the user owns, in one transaction
        users_store.delete_user(user_id)
        del self.users[user_id]
        self._snapshot.pop(user_id, None)

        logger.info(f"Deleted user {username} (ID: {user_id})")

        # --- Cleanup astrodex pictures safely (older uploads lack the <user_id>_ prefix) ---
        from observation.astrodex import ASTRODEX_IMAGES_DIR

        base_images_dir = os.path.realpath(ASTRODEX_IMAGES_DIR)
        for filename in image_filenames:
            file_path = os.path.realpath(os.path.join(base_images_dir, filename))

            if not file_path.startswith(base_images_dir + os.sep):
                continue

            if os.path.exists(file_path):
                try:
                    os.remove(file_path)
                except Exception as remove_error:
                    logger.warning(f"Failed to delete astrodex image {filename}: {remove_error}")

        # Every other file (pictures, session attachments) follows the <user_id>_ naming
        removed = purge_user_files(user_id)
        logger.info(f"Deleted {removed} data file(s) for {username}")

    def list_users(self) -> list[dict[str, Any]]:
        """List all users (without password hashes)"""
        self._reload_users_if_changed()
        return [
            {
                'user_id': user.user_id,
                'username': user.username,
                'role': user.role,
                'created_at': user.created_at,
                'last_login': user.last_login,
                'account_scope': user.account_scope,
                'totp_enabled': user.totp_enabled,
                'display_name': user.display_name,
                'avatar_url': user_identity.avatar_url(user),
                # Address of the page this account opened to the public, None without one
                'public_page_path': user_identity.public_page_path(user),
            }
            for user in self.users.values()
        ]

    def display_names_by_id(self) -> dict[str, str]:
        """``{user_id: name shown to others}`` for every account (display name, else login name).

        This is what every "shared by" label uses, so a member is named the same way
        everywhere.
        """
        self._reload_users_if_changed()
        return {user.user_id: user.display_name for user in self.users.values()}

    def all_users(self):
        """Every account object, freshest copy (read-only use: never save through it)."""
        self._reload_users_if_changed()
        return list(self.users.values())

    # ------------------------------------------------------------------
    # Profile (display name, bio, avatar, Community choices) - see utils/user_identity.py
    # ------------------------------------------------------------------

    def _display_name_taken(self, name: str, exclude_user_id: str):
        """A display name may not read like another member's display name or login name.

        Otherwise anyone could appear as "admin", or as somebody else.
        """
        key = user_identity.name_key(name)
        return any(
            key in (user_identity.name_key(user.username), user_identity.name_key(user.profile.get('display_name')))
            for user in self.users.values()
            if user.user_id != exclude_user_id
        )

    @_serialized_users_write
    def update_user_profile(self, user_id: str, updates: dict[str, Any]):
        """Apply a self-service profile change; raises ``user_identity.ProfileError``."""
        self._reload_users_if_changed()
        user = self.get_user_by_id(user_id)
        if not user:
            raise ValueError("User not found")
        profile = user_identity.apply_profile_update(user.profile, updates)
        name = profile.get('display_name')
        # A name kept as it is does not stand in the way of the other changes
        if name and name != user.profile.get('display_name') and self._display_name_taken(name, user_id):
            raise user_identity.ProfileError('Display name already used', 'profile.error_display_name_taken')
        user.profile = profile
        self.save_users()
        logger.info(f"Updated profile of user {user.username} (ID: {user_id})")
        return copy.deepcopy(user.profile)

    @_serialized_users_write
    def update_public_page(self, user_id: str, updates: dict[str, Any]) -> dict[str, Any]:
        """Change the settings of the member's public page; raises ``user_identity.ProfileError``."""
        self._reload_users_if_changed()
        user = self.get_user_by_id(user_id)
        if not user:
            raise ValueError("User not found")
        profile = user_identity.apply_public_page_update(user.profile, updates)
        page = profile['public_page']
        previous = user_identity.sanitize_profile(user.profile)['public_page']
        if page['slug'] and page['slug'] != previous['slug']:
            self._check_public_slug(page['slug'], user)
        user.profile = profile
        self.save_users()
        if page['enabled'] != previous['enabled']:
            logger.info(f"Public page of user {user.username} {'opened' if page['enabled'] else 'closed'}")
        return copy.deepcopy(page)

    def _check_public_slug(self, slug: str, owner: User) -> None:
        """Refuse an address in use, or one that gives a login name away to anybody who reads it."""
        if user_identity.reads_like(slug, owner.username):
            raise user_identity.ProfileError('The address is the login name', 'public_page.error_slug_login_name')
        for user in self.users.values():
            if user.user_id == owner.user_id:
                continue
            other = user_identity.sanitize_profile(user.profile)['public_page']['slug']
            # One answer for both: it does not tell which of the two it is
            if slug == other or user_identity.reads_like(slug, user.username):
                raise user_identity.ProfileError('Address already used', 'public_page.error_slug_taken')

    def get_user_by_public_slug(self, slug: str) -> User | None:
        """The account whose public page has this address, open or not."""
        if not user_identity.is_public_slug(slug):
            return None
        self._reload_users_if_changed()
        for user in self.users.values():
            page = user.profile.get('public_page')
            if isinstance(page, dict) and page.get('slug') == slug:
                return user
        return None

    @_serialized_users_write
    def set_user_avatar(self, user_id: str, filename: str | None) -> str | None:
        """Point the profile at a new avatar file (None removes it); return the previous file name."""
        self._reload_users_if_changed()
        user = self.get_user_by_id(user_id)
        if not user:
            raise ValueError("User not found")
        previous = (user.profile.get('avatar') or {}).get('filename')
        profile = copy.deepcopy(user.profile)
        profile['avatar'] = {'filename': filename, 'updated_at': datetime.now(UTC).isoformat()} if filename else None
        user.profile = user_identity.sanitize_profile(profile)
        self.save_users()
        return previous

    @_serialized_users_write
    def reset_user_profile(self, user_id: str) -> str | None:
        """Moderation: clear the display name, bio and avatar, and close the public page with its texts.

        Community choices are kept.

        Returns the avatar file name that was dropped, so the caller deletes the file.
        """
        self._reload_users_if_changed()
        user = self.get_user_by_id(user_id)
        if not user:
            raise ValueError("User not found")
        previous = (user.profile.get('avatar') or {}).get('filename')
        profile = copy.deepcopy(user.profile)
        profile.update({'display_name': None, 'bio': '', 'avatar': None, 'public_page': None})
        user.profile = user_identity.sanitize_profile(profile)
        self.save_users()
        logger.info(f"Profile of user {user.username} (ID: {user_id}) reset by an admin")
        return previous

    def authenticate(self, username: str, password: str) -> User | None:
        """The account these credentials open, None when they open none.

        A copy, taken once the password is confirmed: the session is opened with the version the
        account had then, so whatever ends its sessions before the sign-in completes ends that one too.
        """
        self._reload_users_if_changed()
        user = self.get_user_by_username(username)
        # Checked in any case: a refusal that comes sooner would tell that no account has this name
        checked_hash = user.password_hash if user else _NO_ACCOUNT_PASSWORD_HASH
        password_matches = check_password_hash(checked_hash, password)
        if user and password_matches:

            def _sign_in(stored: User) -> User | None:
                # Password hashing above stays outside the write lock: it may have been changed since
                if stored.password_hash != checked_hash:
                    return None
                stored.last_login = datetime.now(UTC).isoformat()
                return copy.copy(stored)

            signed_in = self.modify_user(user.user_id, _sign_in)
            if signed_in:
                logger.info(f"Successful authentication for user {username}")
                return signed_in
        # Log failure without revealing if username exists
        logger.warning(f"Failed authentication attempt for username: {username}")
        return None


# Global user manager instance
user_manager = UserManager()


def get_current_user() -> User | None:
    """The account the current session is signed in as, None when it is not (or no longer) accepted."""
    user_id = session.get('user_id')
    if not isinstance(user_id, str) or 'username' not in session:
        return None
    # By id, never by name: a name can go to another account after a deletion or a renaming
    user = user_manager.get_user_by_id(user_id)
    if user is None or not account_sessions.is_open_for(user) or demo_mode.refuses_session(user):
        return None
    account_sessions.extend_remembered_session()
    return user


# Authentication decorators
def _session_account() -> User | tuple[Response, int]:
    """The account the session is signed in as, or the 401 response to return instead.

    A session can outlive what it was opened with: the account was deleted, its password changed,
    or it was signed out from here while a copy of its cookie remained. It is refused like a missing
    one, so it never reads install data nor reaches a route that expects a user. Its cookie is left
    alone: this answer may belong to a request sent just before the browser received its new cookie,
    which clearing it would delete. The sign-in page clears it (app.py).
    """
    user = get_current_user()
    if user is not None:
        return user
    client_ip = request.remote_addr
    if 'username' in session:
        logger.warning(
            f"Session of {session.get('username')} from {client_ip} refused on {request.path}: no longer valid"
        )
    else:
        logger.warning(f"Unauthorized access attempt to {request.path} from {client_ip} (no valid session cookie)")
    return jsonify({'error': 'Authentication required'}), 401


# Is read-only role, can only access GET endpoints (enforced in route handlers)
def login_required[**P, R](f: Callable[P, R]) -> Callable[P, R | tuple[Response, int]]:
    """Decorator to require a signed-in session whose account still exists"""

    @wraps(f)
    def decorated_function(*args: P.args, **kwargs: P.kwargs) -> R | tuple[Response, int]:
        user = _session_account()
        if not isinstance(user, User):
            return user
        return f(*args, **kwargs)

    return decorated_function


# If user role is user, can access non-admin endpoints (enforced in route handlers)
def user_required[**P, R](f: Callable[P, R]) -> Callable[P, R | tuple[Response, int]]:
    """Decorator to require user or admin role"""

    @wraps(f)
    def decorated_function(*args: P.args, **kwargs: P.kwargs) -> R | tuple[Response, int]:
        user = _session_account()
        if not isinstance(user, User):
            return user

        if not user.can_write():
            client_ip = request.remote_addr
            logger.warning(
                f"User {session.get('username')} from {client_ip} attempted to access"
                f" {request.path} without sufficient permissions"
            )
            return jsonify({'error': 'User access required'}), 403

        return f(*args, **kwargs)

    return decorated_function


# Only admin role can access
def admin_required[**P, R](f: Callable[P, R]) -> Callable[P, R | tuple[Response, int]]:
    """Decorator to require admin role"""

    @wraps(f)
    def decorated_function(*args: P.args, **kwargs: P.kwargs) -> R | tuple[Response, int]:
        user = _session_account()
        if not isinstance(user, User):
            return user

        if not user.is_admin():
            client_ip = request.remote_addr
            logger.warning(
                f"Non-admin user {session.get('username')} from {client_ip} attempted to access {request.path}"
            )
            return jsonify({'error': 'Admin access required'}), 403

        return f(*args, **kwargs)

    return decorated_function
