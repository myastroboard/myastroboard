"""Public page settings Blueprint. Routes: /api/profile/public-page

Where a member opens their public page, chooses its address and its blocks. Signed-in side only;
what visitors read is in ``blueprints/public_page.py``. An open page shows every picture; one is kept off
it by changing that picture, ``PUT /api/astrodex/items/<id>/pictures/<id>`` with ``public_excluded``.
"""

import ipaddress
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

from flask import Blueprint, jsonify, request

from community import public_gallery, public_page
from observation import astrodex
from utils import app_settings, user_identity
from utils.auth import get_current_user, user_manager, user_required
from utils.ingress import external_base_url
from utils.logging_config import get_logger
from utils.repo_config import get_locations_for_user, load_config

if TYPE_CHECKING:
    from utils.auth import User

logger = get_logger(__name__)

public_page_settings_bp = Blueprint('public_page_settings', __name__)

# Constant texts only, like every error of the profile (blueprints/community.py)
_ERROR_MESSAGES = {
    'profile.error_invalid': 'Invalid change',
    'public_page.error_slug_invalid': 'The address may only hold letters a-z, digits and dashes',
    'public_page.error_slug_required': 'Choose an address first',
    'public_page.error_slug_taken': 'Address already used',
    'public_page.error_slug_login_name': 'The address must not be a login name',
    'public_page.error_text_length': 'The text is too long',
    'public_page.error_disabled': 'Public pages are turned off',
}
_LOCAL_SUFFIXES = ('.local', '.lan', '.home', '.internal', '.home.arpa', '.localhost')


def _error(key: str, status: int = 400):
    key = key if key in _ERROR_MESSAGES else 'profile.error_invalid'
    return jsonify({'error': _ERROR_MESSAGES[key], 'error_key': key}), status


def _address_notice(base: str | None) -> str | None:
    """What to tell the member about the address of their page: ``none``, ``local`` or ``http``."""
    if not base:
        return 'none'
    parts = urlsplit(base)
    host = (parts.hostname or '').lower()
    try:
        address = ipaddress.ip_address(host)
        local = not address.is_global
    except ValueError:
        local = '.' not in host or host.endswith(_LOCAL_SUFFIXES)
    if local:
        return 'local'
    return 'http' if parts.scheme != 'https' else None


def _own_pictures(user_id: str) -> list[dict[str, Any]]:
    """The member's pictures that have a file, newest first, with the ones kept off the page."""
    pictures = [
        {
            'item_id': item['id'],
            'picture_id': picture.get('id'),
            'filename': picture.get('filename'),
            'name': item['name'],
            'date': (picture.get('date') or '')[:10],
            'excluded': astrodex.PUBLIC_EXCLUDED_FIELD in picture,
        }
        for item in astrodex.load_user_astrodex(user_id).get('items', [])
        for picture in item['pictures']
        if astrodex.picture_file_path(user_id, picture.get('filename'))
    ]
    pictures.sort(key=lambda picture: picture['date'], reverse=True)
    return pictures


def _payload(user: User) -> dict[str, Any]:
    config = load_config()
    settings = user_identity.sanitize_profile(user.profile)['public_page']
    base = external_base_url()
    return {
        'allowed': app_settings.public_pages_enabled(),
        'settings': settings,
        'base_url': f'{base}/u/' if base else None,
        'address_notice': _address_notice(base),
        'gallery_allowed': public_page.gallery_allowed(config),
        'gallery_limit': public_gallery.GALLERY_LIMIT,
        'indexing_allowed': app_settings.get_app_settings().get('search_engine_indexing') is True,
        'locations': [
            {'id': location.get('id'), 'name': location.get('name')}
            for location in get_locations_for_user(config, user)
        ],
        'pictures': _own_pictures(str(user.user_id)),
        'limits': {
            'slug': user_identity.PUBLIC_SLUG_MAX_LENGTH,
            'title': user_identity.PUBLIC_TITLE_MAX_LENGTH,
            'about': user_identity.PUBLIC_ABOUT_MAX_LENGTH,
        },
    }


@public_page_settings_bp.route('/api/profile/public-page', methods=['GET'])
@user_required
def get_public_page_settings():
    """The settings of the caller's public page, with what the page for changing them needs."""
    try:
        user = get_current_user()
        if not user:  # pragma: no cover
            return jsonify({'error': 'User not authenticated'}), 401
        return jsonify(_payload(user))
    except Exception as error:
        logger.error(f'Error reading the public page settings: {error}')
        return jsonify({'error': 'Internal server error'}), 500


@public_page_settings_bp.route('/api/profile/public-page', methods=['PUT'])
@user_required
def update_public_page_settings():
    """Change the caller's public page (partial update). Closing it always works."""
    try:
        user = get_current_user()
        if not user:  # pragma: no cover
            return jsonify({'error': 'User not authenticated'}), 401
        updates = request.get_json(silent=True)
        if not isinstance(updates, dict):
            return _error('profile.error_invalid')
        if updates.get('enabled') is True and not app_settings.public_pages_enabled():
            return _error('public_page.error_disabled', 403)
        location_id = updates.get('location_id')
        if location_id and all(
            location.get('id') != location_id for location in get_locations_for_user(load_config(), user)
        ):
            return _error('profile.error_invalid')
        user_manager.update_public_page(user.user_id, updates)
        fresh = user_manager.get_user_by_id(user.user_id)
        if fresh is None:
            raise LookupError('The account no longer exists')
        return jsonify({'status': 'success', **_payload(fresh)})
    except user_identity.ProfileError as error:
        return _error(error.key)
    except Exception as error:
        logger.error(f'Error changing the public page settings: {error}')
        return jsonify({'error': 'Internal server error'}), 500
