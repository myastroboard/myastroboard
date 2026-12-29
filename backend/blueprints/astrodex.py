"""Astrodex + beginner catalog Blueprint. Routes: /api/astrodex/*, /api/beginner-catalog"""

import os
import uuid
from typing import TYPE_CHECKING, Any

from flask import Blueprint, Response, jsonify, request, send_from_directory
from werkzeug.utils import secure_filename

from blueprints.plan_my_night import _resolve_requested_language
from blueprints.skytonight_api import _preload_all_current_plan_entries
from equipment import equipment_profiles
from observation import astrodex, beginner_catalog, catalogue_collection, wishlist
from skytonight import skytonight_targets
from skytonight.skytonight_storage import get_dso_results_file, has_dso_results
from utils import load_json_file
from utils import normalize_catalogue_key as _normalize_catalogue_key_for_difficulty
from utils.auth import get_current_user, login_required, user_manager, user_required
from utils.constellation_names import full_constellation_name
from utils.image_privacy import strip_image_metadata
from utils.image_thumbnails import PREVIEW_SIZES, THUMBNAIL_MIMETYPE, thumbnail_bytes
from utils.logging_config import get_logger
from utils.repo_config import get_location_by_id, get_locations_for_user, load_config
from utils.route_helpers import _resolve_active_location

if TYPE_CHECKING:
    from utils.auth import User

logger = get_logger(__name__)

astrodex_bp = Blueprint('astrodex', __name__)

_EMPTY_PICTURE_LOCATION = {
    'location_id': None,
    'location_name': None,
    'latitude': None,
    'longitude': None,
    'elevation': None,
}


def _safe_picture_coordinate(value: float | str | None, min_value: int, max_value: int):
    """Best-effort float parse for a manually-typed coordinate. Returns None
    for anything empty, unparseable, or out of range - a bad value is simply
    dropped (same low-stakes trust level as notes), not a 400."""
    if value is None or value == '':
        return None
    try:
        parsed = float(value)
    except TypeError, ValueError:
        return None
    if not (min_value <= parsed <= max_value):
        return None
    return parsed


def _validate_and_coerce_picture_rating(picture_data: dict[str, Any]) -> Any:
    """Validate picture_data['rating'] in place (0.0-5.0 in 0.5 steps) and coerce it to a clean
    float, or None if left blank. Returns an error message string on failure, else None.

    Unlike coordinates/notes, a bad rating is rejected (400) rather than silently dropped - it's a
    value the user explicitly set via a star-rating widget, not a loosely-typed free-text field.
    """
    value = picture_data.get('rating')
    if value is None or value == '':
        picture_data['rating'] = None
        return None
    try:
        rating = float(value)
    except TypeError, ValueError:
        return 'rating must be a number between 0 and 5'
    if not (0 <= rating <= 5) or (rating * 2) != int(round(rating * 2)):
        return 'rating must be between 0 and 5 in 0.5 steps'
    picture_data['rating'] = rating
    return None


def _validate_and_coerce_picture_capture(picture_data: dict[str, Any]) -> Any:
    """Validate/coerce picture_data['exposition_time'], ['frames'] and
    ['integration_minutes'] in place. Only touches keys actually present, so a PUT that
    edits unrelated fields (notes, iso, ...) never disturbs these.

    Unlike coordinates/notes, these are structured numeric fields entered through
    dedicated number inputs (v1.3+, tightened from free text) so a bad value is rejected
    (400) rather than silently dropped - same trust level as rating. A pre-v1.3 picture's
    legacy free-text exposition_time is left untouched by whatever created it and is
    never sent back by the edit form (it shows a notice instead), so it can't reach here.
    """
    if 'exposition_time' in picture_data:
        value = picture_data['exposition_time']
        if value is None or value == '':
            picture_data['exposition_time'] = None
        else:
            try:
                seconds = int(value)
            except TypeError, ValueError:
                return 'exposition_time must be a whole number of seconds'
            if seconds < 0:
                return 'exposition_time must be a whole number of seconds'
            picture_data['exposition_time'] = seconds

    if 'frames' in picture_data:
        value = picture_data['frames']
        if value is None or value == '':
            picture_data['frames'] = None
        else:
            try:
                frames = int(value)
            except TypeError, ValueError:
                return 'frames must be a whole number'
            if frames < 0:
                return 'frames must be a whole number'
            picture_data['frames'] = frames

    if 'integration_minutes' in picture_data:
        value = picture_data['integration_minutes']
        if value is None or value == '':
            picture_data['integration_minutes'] = None
        else:
            try:
                integration = float(value)
            except TypeError, ValueError:
                return 'integration_minutes must be a number'
            if integration < 0:
                return 'integration_minutes must be a number'
            picture_data['integration_minutes'] = integration

    return None


def _resolve_picture_combination_reference(combination_id: str | None, user_id: str) -> str | None:
    """Return combination_id if it resolves to an accessible (own or shared) combination for this
    user, else None. Resolved server-side so a picture can never end up tagged with a combination
    id that doesn't actually exist or that the uploader has no access to."""
    if not combination_id:
        return None
    if equipment_profiles.get_combination(user_id, combination_id):
        return combination_id
    shared = equipment_profiles.load_all_shared_combinations(user_id)
    if any(combo['id'] == combination_id for combo in shared):
        return combination_id
    return None


def _resolve_picture_location_snapshot(
    location_id: str | None,
    user: User | None,
    custom_name: str | None = None,
    custom_latitude: float | str | None = None,
    custom_longitude: float | str | None = None,
) -> dict[str, Any]:
    """Resolve a picture's location into a frozen Astrodex snapshot (v1.2):
    either a preset (looked up + access-checked server-side) or a free-text
    "somewhere else" label the uploader typed themselves - a one-off trip
    isn't worth turning into an admin-managed preset.

    Preset coordinates are looked up server-side - never trusted from the
    client - and restricted to locations the user can actually access, so a
    picture can't be tagged with coordinates the uploader has no attribution
    to. A custom label's coordinates are optional and exactly what the
    uploader typed (same trust level as notes - it's a label
    on their own picture, not an access-control boundary). Everything empty
    resolves to "no location" rather than an error, since clearing a
    picture's location is a valid choice.
    """
    if location_id:
        config = load_config()
        accessible_ids = {loc['id'] for loc in get_locations_for_user(config, user)}
        if location_id in accessible_ids:
            location = get_location_by_id(config, location_id)
            if location:
                return {
                    'location_id': location['id'],
                    'location_name': location.get('name'),
                    'latitude': location.get('latitude'),
                    'longitude': location.get('longitude'),
                    'elevation': location.get('elevation'),
                }
        # location_id supplied but doesn't resolve to a real/accessible preset -
        # fall through; a custom label (if any) can still stand on its own.

    custom_name = (custom_name or '').strip()
    if custom_name:
        return {
            'location_id': None,
            'location_name': custom_name,
            'latitude': _safe_picture_coordinate(custom_latitude, -90, 90),
            'longitude': _safe_picture_coordinate(custom_longitude, -180, 180),
            'elevation': None,
        }

    return dict(_EMPTY_PICTURE_LOCATION)


_difficulty_lookup_cache: dict[str, dict[str, Any]] = {}


def _build_difficulty_lookup(location_id: str | None = None) -> dict[str, str]:
    """Build a normalized-catalogue-name -> difficulty lookup from a location's dso_results.json.

    Cached in memory per location, keyed by the file's mtime - dso_results.json is only
    rewritten by the twice-daily SkyTonight calculation job, so rebuilding this on every
    /api/astrodex request is wasted work.
    """
    dso_results_file = get_dso_results_file(location_id)
    try:
        cache_key = os.path.getmtime(dso_results_file)
    except OSError:
        cache_key = None

    slot = _difficulty_lookup_cache.get(location_id or '')
    if slot is not None and slot['data'] is not None and slot['key'] == cache_key:
        return slot['data']

    dso_data = load_json_file(dso_results_file, default={})
    lookup: dict[str, str] = {}
    for entry in dso_data.get('deep_sky', []) if isinstance(dso_data, dict) else []:
        difficulty = entry.get('difficulty')
        catalogue_names = entry.get('catalogue_names', {})
        if not difficulty or not isinstance(catalogue_names, dict):
            continue
        for name in catalogue_names.values():
            key = _normalize_catalogue_key_for_difficulty(name)
            if key:
                lookup[key] = difficulty

    _difficulty_lookup_cache[location_id or ''] = {'data': lookup, 'key': cache_key}
    return lookup


def _enrich_astrodex_items_with_difficulty(items: list[Any], location_id: str | None = None) -> list[Any]:
    """Attach a `difficulty` field to each Astrodex item by cross-referencing SkyTonight's dso_results.json.

    Items with no catalogue/name match (e.g. manual entries not present in SkyTonight's
    catalogue) get `difficulty: None` rather than a guessed value.
    """
    lookup = _build_difficulty_lookup(location_id)
    for item in items:
        if not isinstance(item, dict):
            continue
        catalogue_key = _normalize_catalogue_key_for_difficulty(item.get('catalogue'))
        name_key = _normalize_catalogue_key_for_difficulty(item.get('name'))
        item['difficulty'] = lookup.get(catalogue_key) or lookup.get(name_key)
    return items


@astrodex_bp.route('/api/astrodex', methods=['GET'])
@login_required
def get_astrodex():
    """Get user's astrodex collection"""
    try:
        user = get_current_user()
        user_id = user.user_id if user else None
        if not user_id or not user:  # pragma: no cover
            return jsonify({'error': 'User not authenticated'}), 401

        config = load_config()
        private_mode = bool(config.get('astrodex', {}).get('private', False))
        usernames_by_id = user_manager.display_names_by_id()

        astrodex_data = astrodex.get_visible_astrodex(
            current_user_id=user_id,
            current_username=user.username,
            private_mode=private_mode,
            usernames_by_id=usernames_by_id,
        )
        _enrich_astrodex_items_with_difficulty(astrodex_data.get('items', []), _resolve_active_location().get('id'))

        from observation.observation_sessions import build_astrodex_session_backlink_index

        matches_by_item, first_match_by_picture = build_astrodex_session_backlink_index(user_id)
        _apply_observation_session_backlinks(astrodex_data.get('items', []), matches_by_item, first_match_by_picture)

        return jsonify(
            {
                'items': astrodex_data.get('items', []),
                'stats': astrodex_data.get('stats', {}),
                'created_at': astrodex_data.get('created_at'),
                'updated_at': astrodex_data.get('updated_at'),
                'private_mode': astrodex_data.get('private_mode', private_mode),
                'current_user_id': user_id,
            }
        )
    except Exception as e:
        logger.error(f"Error getting astrodex: {e}")
        return jsonify({'error': 'Internal server error'}), 500


@astrodex_bp.route('/api/astrodex/map', methods=['GET'])
@login_required
def get_astrodex_map():
    """Get a flat list of geotagged Astrodex pictures for the Photo Map sub-tab.

    Gated by its own dedicated config['astrodex']['map_private'] flag, independent
    from the general astrodex 'private' flag used by /api/astrodex - see
    get_astrodex_map_points()'s docstring for why.
    """
    try:
        user = get_current_user()
        user_id = user.user_id if user else None
        if not user_id or not user:  # pragma: no cover
            return jsonify({'error': 'User not authenticated'}), 401

        config = load_config()
        map_private = bool(config.get('astrodex', {}).get('map_private', False))
        usernames_by_id = user_manager.display_names_by_id()

        map_data = astrodex.get_astrodex_map_points(
            current_user_id=user_id,
            current_username=user.username,
            map_private=map_private,
            usernames_by_id=usernames_by_id,
        )

        return jsonify(map_data)
    except Exception as e:
        logger.error(f"Error getting astrodex map points: {e}")
        return jsonify({'error': 'Internal server error'}), 500


@astrodex_bp.route('/api/beginner-catalog', methods=['GET'])
@login_required
def get_beginner_catalog():
    """Return the curated beginner-friendly DSO catalog, enriched with the user's SkyTonight/Astrodex/Plan state."""
    try:
        user = get_current_user()
        if not user:  # pragma: no cover
            return jsonify({'error': 'User not authenticated'}), 401

        lang = _resolve_requested_language()
        visible_only_param = request.args.get('visible_only', 'true')
        visible_only = str(visible_only_param).strip().lower() != 'false'

        catalog = beginner_catalog.load_beginner_catalog()
        catalog = beginner_catalog.translate_catalog_entries(catalog, lang)

        active_location_id = _resolve_active_location().get('id')
        dso_results = load_json_file(get_dso_results_file(active_location_id), default={})
        astrodex_payload = astrodex.load_user_astrodex(user.user_id, user.username)
        user_astrodex_items = astrodex_payload.get('items', []) if isinstance(astrodex_payload, dict) else []
        # Aggregate across all telescope-scoped plans and only count "current" (non-archived)
        # ones, matching /api/skytonight/recommendations so "already planned" status agrees
        # between the two panels instead of only reflecting the default no-telescope plan.
        user_plan_entries = _preload_all_current_plan_entries(user.user_id, user.username)

        wishlist_index = wishlist.build_wishlist_index(
            wishlist.load_user_wishlist(user.user_id, user.username).get('items', [])
        )
        catalog = beginner_catalog.enrich_with_skytonight(
            catalog,
            dso_results,
            user_astrodex_items,
            user_plan_entries,
            location_id=active_location_id,
            wishlist_index=wishlist_index,
        )

        # Only apply the visible_only filter when results actually exist - per spec, an
        # empty/missing dso_results.json (no calculation run yet) returns everything.
        if visible_only and has_dso_results(active_location_id):
            objects = [entry for entry in catalog if entry.get('visible_tonight')]
        else:
            objects = catalog

        visible_tonight_count = sum(1 for entry in catalog if entry.get('visible_tonight'))

        return jsonify(
            {
                'objects': objects,
                'total': len(catalog),
                'visible_tonight': visible_tonight_count,
            }
        )
    except Exception as e:
        logger.error(f"Error getting beginner catalog: {e}")
        return jsonify({'error': 'Internal server error'}), 500


@astrodex_bp.route('/api/astrodex/items', methods=['POST'])
@user_required
def add_astrodex_item():
    """Add item to user's astrodex"""
    try:
        user = get_current_user()
        user_id = user.user_id if user else None
        if not user_id or not user:  # pragma: no cover
            return jsonify({'error': 'User not authenticated'}), 401

        item_data = request.json

        if not item_data.get('name'):
            return jsonify({'error': 'Item name is required'}), 400

        # Check if item already exists (exact name or catalogue aliases)
        existing = astrodex.find_item_in_astrodex(user_id, item_data['name'], item_data.get('catalogue', ''))
        if existing:
            return (
                jsonify(
                    {
                        'error': 'duplicate',
                        'existing_item': {'id': existing['id'], 'name': existing.get('name', '')},
                    }
                ),
                409,
            )

        new_item = astrodex.create_astrodex_item(user_id, item_data, user.username)

        if new_item:
            return jsonify({'status': 'success', 'item': new_item})
        else:
            return jsonify({'error': 'Failed to create item'}), 500
    except Exception as e:
        logger.error(f"Error adding astrodex item: {e}")
        return jsonify({'error': 'Internal server error'}), 500


@astrodex_bp.route('/api/astrodex/items/<item_id>/catalogue-name', methods=['POST'])
@user_required
def switch_astrodex_item_catalogue_name(item_id: str):
    """Switch Astrodex item displayed name to a catalogue-specific alias."""
    try:
        user = get_current_user()
        user_id = user.user_id if user else None
        if not user_id:  # pragma: no cover
            return jsonify({'error': 'User not authenticated'}), 401

        data = request.json or {}
        target_catalogue = data.get('catalogue', '')

        if not target_catalogue:
            return jsonify({'error': 'Target catalogue is required'}), 400

        updated_item = astrodex.switch_item_catalogue_name(user_id, item_id, target_catalogue)
        if updated_item:
            return jsonify({'status': 'success', 'item': updated_item})

        return jsonify({'error': 'Item not found'}), 404
    except ValueError as e:
        logger.warning(f"Value error switching astrodex item catalogue name: {e}")
        return jsonify({'error': 'Invalid input'}), 400
    except Exception as e:
        logger.error(f"Error switching astrodex item catalogue name: {e}")
        return jsonify({'error': 'Internal server error'}), 500


def _apply_observation_session_backlinks(
    items: list[dict[str, Any]], matches_by_item: dict[str, Any], first_match_by_picture: dict[str, Any]
) -> None:
    """Attach 'which Observation Log session produced this' to items/pictures in place.

    ``matches_by_item``/``first_match_by_picture`` come from
    observation_sessions.build_astrodex_session_backlink_index() - built once per
    request by the caller, not per item. Mutates the freshly-loaded items in place;
    load_user_astrodex() has no caching, so this never leaks into a later save.
    """
    for item in items:
        item_id = item.get('id')
        item['observation_sessions'] = matches_by_item.get(item_id, []) if item_id is not None else []
        # 'own_pictures' (private_mode's own-copy list, and the merged view's
        # current-user-only list) is a *separate* deepcopy taken before this runs
        # (observation/astrodex.py's get_visible_astrodex()), not the same objects as
        # 'pictures' - the frontend's picture grid renders from own_pictures when
        # present, so both lists need the field.
        for pictures_key in ('pictures', 'own_pictures'):
            for picture in item.get(pictures_key, []) or []:
                picture_id = picture.get('id')
                picture['observation_session'] = first_match_by_picture.get(picture_id) if picture_id else None


def _with_observation_session_backlinks(user_id: str, item: dict[str, Any]) -> dict[str, Any]:
    """Single-item variant of _apply_observation_session_backlinks(), for the one-item GET route."""
    from observation.observation_sessions import build_astrodex_session_backlink_index

    matches_by_item, first_match_by_picture = build_astrodex_session_backlink_index(user_id)
    _apply_observation_session_backlinks([item], matches_by_item, first_match_by_picture)
    return item


@astrodex_bp.route('/api/astrodex/items/<item_id>', methods=['GET'])
@login_required
def get_astrodex_item_api(item_id: str):
    """Get a specific astrodex item"""
    try:
        user = get_current_user()
        user_id = user.user_id if user else None
        if not user_id:  # pragma: no cover
            return jsonify({'error': 'User not authenticated'}), 401

        item = astrodex.get_astrodex_item(user_id, item_id)

        if item:
            return jsonify(_with_observation_session_backlinks(user_id, item))
        else:
            return jsonify({'error': 'Item not found'}), 404
    except Exception as e:
        logger.error(f"Error getting astrodex item: {e}")
        return jsonify({'error': 'Internal server error'}), 500


@astrodex_bp.route('/api/astrodex/items/<item_id>', methods=['PUT'])
@user_required
def update_astrodex_item_api(item_id: str):
    """Update an astrodex item"""
    try:
        user = get_current_user()
        user_id = user.user_id if user else None
        if not user_id:  # pragma: no cover
            return jsonify({'error': 'User not authenticated'}), 401

        updates = request.json

        updated_item = astrodex.update_astrodex_item(user_id, item_id, updates)

        if updated_item:
            return jsonify({'status': 'success', 'item': updated_item})
        else:
            return jsonify({'error': 'Item not found'}), 404
    except Exception as e:
        logger.error(f"Error updating astrodex item: {e}")
        return jsonify({'error': 'Internal server error'}), 500


@astrodex_bp.route('/api/astrodex/items/<item_id>', methods=['DELETE'])
@user_required
def delete_astrodex_item_api(item_id: str):
    """Delete an astrodex item"""
    try:
        user = get_current_user()
        user_id = user.user_id if user else None
        if not user_id:  # pragma: no cover
            return jsonify({'error': 'User not authenticated'}), 401

        if astrodex.delete_astrodex_item(user_id, item_id):
            return jsonify({'status': 'success'})
        else:
            return jsonify({'error': 'Item not found'}), 404
    except Exception as e:
        logger.error(f"Error deleting astrodex item: {e}")
        return jsonify({'error': 'Internal server error'}), 500


@astrodex_bp.route('/api/astrodex/items/<item_id>/pictures', methods=['POST'])
@user_required
def add_picture_to_astrodex_item(item_id: str):
    """Add a picture to an astrodex item"""
    try:
        user = get_current_user()
        user_id = user.user_id if user else None
        if not user_id:  # pragma: no cover
            return jsonify({'error': 'User not authenticated'}), 401

        picture_data = request.json

        # The file must be one this account uploaded; a picture without a file has no name.
        filename = picture_data.get('filename')
        if filename and not astrodex.is_own_upload(user_id, filename):
            return jsonify({'error': 'Invalid filename'}), 400

        rating_error = _validate_and_coerce_picture_rating(picture_data)
        if rating_error:
            return jsonify({'error': rating_error}), 400

        capture_error = _validate_and_coerce_picture_capture(picture_data)
        if capture_error:
            return jsonify({'error': capture_error}), 400

        # Equipment: either a real combination (validated/resolved server-side, same trust model
        # as location below) or the free-text "Other equipment" path - never both meaningfully,
        # though the backend stays permissive about device/filters like any other free-text field.
        picture_data['combination_id'] = _resolve_picture_combination_reference(
            picture_data.get('combination_id'), user_id
        )
        used_components = picture_data.get('combination_used_components')
        picture_data['combination_used_components'] = used_components if isinstance(used_components, dict) else None

        # Location is resolved server-side (v1.2) - never trust client-supplied
        # preset coordinates. Uses the uploader's explicit choice (a preset id
        # or a free-text "somewhere else" label) if they picked one, else
        # falls back to their current active location. Independent of the
        # item's own location, since a single item can be re-imaged from
        # different sites across multiple sessions.
        requested_location_id = picture_data.get('location_id')
        custom_name = picture_data.get('location_name')
        if not requested_location_id and not (custom_name or '').strip():
            requested_location_id = _resolve_active_location().get('id')
        picture_data.update(
            _resolve_picture_location_snapshot(
                requested_location_id,
                user,
                custom_name=custom_name,
                custom_latitude=picture_data.get('latitude'),
                custom_longitude=picture_data.get('longitude'),
            )
        )

        new_picture = astrodex.add_picture_to_item(user_id, item_id, picture_data)

        if new_picture:
            return jsonify({'status': 'success', 'picture': new_picture})
        else:
            return jsonify({'error': 'Item not found or failed to add picture'}), 404
    except Exception as e:
        logger.error(f"Error adding picture: {e}")
        return jsonify({'error': 'Internal server error'}), 500


@astrodex_bp.route('/api/astrodex/items/<item_id>/pictures/<picture_id>', methods=['PUT'])
@user_required
def update_picture_api(item_id: str, picture_id: str) -> Response | tuple[Response, int]:
    """Update a picture in an astrodex item"""
    try:
        user = get_current_user()
        user_id = user.user_id if user else None
        if not user_id:  # pragma: no cover
            return jsonify({'error': 'User not authenticated'}), 401

        updates = request.json

        if 'rating' in updates:
            rating_error = _validate_and_coerce_picture_rating(updates)
            if rating_error:
                return jsonify({'error': rating_error}), 400

        capture_error = _validate_and_coerce_picture_capture(updates)
        if capture_error:
            return jsonify({'error': capture_error}), 400

        # Equipment fields, like location below, are only touched if this edit explicitly
        # included them - editing unrelated fields (notes, exposure, ...) must never disturb an
        # existing combination link.
        if 'combination_id' in updates:
            updates['combination_id'] = _resolve_picture_combination_reference(updates.get('combination_id'), user_id)
        if 'combination_used_components' in updates:
            used_components = updates.get('combination_used_components')
            updates['combination_used_components'] = used_components if isinstance(used_components, dict) else None

        # Location is resolved server-side (v1.2) and only touched if this
        # edit explicitly included location_id and/or location_name - editing
        # unrelated fields (notes, filters, ...) must never disturb an
        # existing location. Both empty/absent means "clear the location",
        # which _resolve_picture_location_snapshot turns into the all-None
        # snapshot.
        if 'location_id' in updates or 'location_name' in updates:
            updates.update(
                _resolve_picture_location_snapshot(
                    updates.get('location_id'),
                    user,
                    custom_name=updates.get('location_name'),
                    custom_latitude=updates.get('latitude'),
                    custom_longitude=updates.get('longitude'),
                )
            )

        updated_picture = astrodex.update_picture(user_id, item_id, picture_id, updates)

        if updated_picture:
            return jsonify({'status': 'success', 'picture': updated_picture})
        else:
            return jsonify({'error': 'Picture not found'}), 404
    except Exception as e:
        logger.error(f"Error updating picture: {e}")
        return jsonify({'error': 'Internal server error'}), 500


@astrodex_bp.route('/api/astrodex/items/<item_id>/pictures/<picture_id>', methods=['DELETE'])
@user_required
def delete_picture_api(item_id: str, picture_id: str):
    """Delete a picture from an astrodex item"""
    try:
        user = get_current_user()
        user_id = user.user_id if user else None
        if not user_id:  # pragma: no cover
            return jsonify({'error': 'User not authenticated'}), 401

        if astrodex.delete_picture(user_id, item_id, picture_id):
            return jsonify({'status': 'success'})
        else:
            return jsonify({'error': 'Picture not found'}), 404
    except Exception as e:
        logger.error(f"Error deleting picture: {e}")
        return jsonify({'error': 'Internal server error'}), 500


@astrodex_bp.route('/api/astrodex/items/<item_id>/pictures/<picture_id>/main', methods=['POST'])
@user_required
def set_main_picture_api(item_id: str, picture_id: str):
    """Set a picture as the main picture for an item"""
    try:
        user = get_current_user()
        user_id = user.user_id if user else None
        if not user_id:  # pragma: no cover
            return jsonify({'error': 'User not authenticated'}), 401

        if astrodex.set_main_picture(user_id, item_id, picture_id):
            return jsonify({'status': 'success'})
        else:
            return jsonify({'error': 'Picture not found'}), 404
    except Exception as e:
        logger.error(f"Error setting main picture: {e}")
        return jsonify({'error': 'Internal server error'}), 500


@astrodex_bp.route('/api/astrodex/upload', methods=['POST'])
@user_required
def upload_astrodex_image():
    """Upload an image for astrodex safely"""
    try:
        if 'file' not in request.files:
            logger.warning("No file part in the request")
            return jsonify({'error': 'No file provided'}), 400

        file = request.files['file']
        if not file or not file.filename:
            logger.warning("No file selected for upload")
            return jsonify({'error': 'No file selected'}), 400

        # Strict extension validation
        allowed_extensions = {'png', 'jpg', 'jpeg', 'gif', 'webp'}

        original_filename = secure_filename(file.filename)
        if '.' not in original_filename:
            logger.warning(f"File name does not have an extension: {original_filename}")
            return jsonify({'error': 'Invalid file name'}), 400

        file_ext = original_filename.rsplit('.', 1)[1].lower()
        if file_ext not in allowed_extensions:
            logger.warning(f"Invalid file type: {file_ext}")
            return jsonify({'error': 'Invalid file type'}), 400

        # Validate user
        try:
            user = get_current_user()
            user_id = user.user_id if user else None
            if not user_id:  # pragma: no cover
                logger.warning("User not authenticated for file upload")
                return jsonify({'error': 'User not authenticated'}), 401

        except TypeError, ValueError:  # pragma: no cover - defensive: reading user_id raises neither
            logger.warning("Invalid user ID")
            return jsonify({'error': 'Invalid user ID'}), 400

        # Strip EXIF/GPS and other metadata: the picture is visible to other users.
        try:
            image_bytes = strip_image_metadata(file.read())
        except ValueError as error:
            logger.warning(f"Rejected astrodex upload that is not a valid image: {error}")
            return jsonify({'error': 'Invalid image file'}), 400

        # Generate safe unique filename
        unique_filename = f"{user_id}_{uuid.uuid4()}.{file_ext}"

        # Ensure directory exists
        astrodex.ensure_astrodex_directories()

        base_dir = os.path.realpath(astrodex.ASTRODEX_IMAGES_DIR)
        file_path = os.path.realpath(os.path.join(base_dir, unique_filename))

        # Confinement check (anti path traversal). realpath + startswith
        # (rather than os.path.commonpath) is the pattern CodeQL's
        # py/path-injection query recognises as a sanitizer barrier.
        if not file_path.startswith(base_dir + os.sep):
            logger.warning(f"Attempted path traversal attack: {file_path}")
            return jsonify({'error': 'Invalid file path'}), 400

        with open(file_path, 'wb') as handle:
            handle.write(image_bytes)

        return jsonify({'status': 'success', 'filename': unique_filename})

    except Exception:
        logger.exception("Error uploading astrodex image")
        return jsonify({'error': 'Internal server error'}), 500


# A picture's file name never changes content (each upload gets a new name), so its preview
# can be kept by the browser; an hour bounds how long one stays after the picture is deleted.
_PREVIEW_MAX_AGE_SECONDS = 3600


def _astrodex_image_preview(filename: str, max_side: int) -> Response | None:
    """The preview response of an Astrodex picture, or None to fall back to the original."""
    base_dir = os.path.realpath(astrodex.ASTRODEX_IMAGES_DIR)
    file_path = os.path.realpath(os.path.join(base_dir, filename))
    if not file_path.startswith(base_dir + os.sep):
        return None
    data = thumbnail_bytes(file_path, max_side)
    if data is None:
        return None
    response = Response(data, mimetype=THUMBNAIL_MIMETYPE)
    response.headers['Cache-Control'] = f'private, max-age={_PREVIEW_MAX_AGE_SECONDS}'
    response.headers['X-Content-Type-Options'] = 'nosniff'
    return response


@astrodex_bp.route('/api/astrodex/images/<filename>', methods=['GET'])
@login_required
def get_astrodex_image(filename: str):
    """Serve an astrodex image; ``?size=thumb`` or ``?size=medium`` serves a WebP preview instead.

    Previews are for pages that show many pictures at once (the Community feed, the Astrodex
    grid, montages): the original file is often a multi-megabyte astrophoto.
    """
    try:
        user = get_current_user()
        user_id = user.user_id if user else None
        if not user_id:  # pragma: no cover
            return jsonify({'error': 'User not authenticated'}), 401

        config = load_config()
        private_mode = bool(config.get('astrodex', {}).get('private', False))
        usernames_by_id = user_manager.display_names_by_id()

        if not astrodex.can_user_view_image(user_id, filename, private_mode, usernames_by_id):
            return jsonify({'error': 'Image not accessible'}), 403

        max_side = PREVIEW_SIZES.get(request.args.get('size', ''))
        if max_side:
            preview = _astrodex_image_preview(filename, max_side)
            if preview is not None:
                return preview
        return send_from_directory(astrodex.ASTRODEX_IMAGES_DIR, filename)
    except Exception as e:
        logger.error(f"Error serving image: {e}")
        return jsonify({'error': 'Image not found'}), 404


@astrodex_bp.route('/api/astrodex/check/<item_name>', methods=['GET'])
@login_required
def check_item_in_astrodex(item_name: str):
    """Check if an item is in user's astrodex"""
    try:
        user = get_current_user()
        user_id = user.user_id if user else None
        if not user_id:  # pragma: no cover
            return jsonify({'error': 'User not authenticated'}), 401
        is_in_astrodex = astrodex.is_item_in_astrodex(user_id, item_name)

        return jsonify({'in_astrodex': is_in_astrodex})
    except Exception as e:
        logger.error(f"Error checking astrodex: {e}")
        return jsonify({'error': 'Internal server error'}), 500


@astrodex_bp.route('/api/astrodex/collection/catalogues', methods=['GET'])
@login_required
def get_collection_catalogues():
    """List the catalogues browsable in the Catalogue Collection sub-tab, with caught counts."""
    try:
        user = get_current_user()
        if not user:  # pragma: no cover
            return jsonify({'error': 'User not authenticated'}), 401

        items = astrodex.load_user_astrodex(user.user_id, user.username).get('items', [])
        return jsonify({'catalogues': catalogue_collection.list_catalogues(items)})
    except Exception as e:
        logger.error(f"Error listing collection catalogues: {e}")
        return jsonify({'error': 'Internal server error'}), 500


@astrodex_bp.route('/api/astrodex/collection', methods=['GET'])
@login_required
def get_collection_page():
    """Return one filtered, sorted, paginated page of a catalogue's collection cards."""
    try:
        user = get_current_user()
        if not user:  # pragma: no cover
            return jsonify({'error': 'User not authenticated'}), 401

        catalogue = request.args.get('catalogue', '').strip()
        if not catalogue:
            return jsonify({'error': 'Missing catalogue'}), 400

        items = astrodex.load_user_astrodex(user.user_id, user.username).get('items', [])
        wishlist_index = wishlist.build_wishlist_index(
            wishlist.load_user_wishlist(user.user_id, user.username).get('items', [])
        )
        return jsonify(
            catalogue_collection.get_collection_page(
                catalogue,
                items,
                page=request.args.get('page', default=0, type=int) or 0,
                page_size=(
                    request.args.get('page_size', default=catalogue_collection.DEFAULT_PAGE_SIZE, type=int)
                    or catalogue_collection.DEFAULT_PAGE_SIZE
                ),
                sort=request.args.get('sort', 'catalogue_id'),
                order=request.args.get('order', 'asc'),
                search=request.args.get('q', ''),
                object_type=request.args.get('type', '').strip(),
                constellation=request.args.get('constellation', '').strip(),
                caught=request.args.get('caught', 'all'),
                difficulty=request.args.get('difficulty', '').strip(),
                wishlist_index=wishlist_index,
            )
        )
    except Exception as e:
        logger.error(f"Error building collection page: {e}")
        return jsonify({'error': 'Internal server error'}), 500


@astrodex_bp.route('/api/astrodex/constellations', methods=['GET'])
@login_required
def get_constellations():
    """Get list of constellation names"""
    try:
        constellations = astrodex.get_constellations_list()
        return jsonify({'constellations': constellations})
    except Exception as e:
        logger.error(f"Error getting constellations: {e}")
        return jsonify({'error': 'Internal server error'}), 500


@astrodex_bp.route('/api/astrodex/catalogue-lookup', methods=['GET'])
@login_required
def astrodex_catalogue_lookup():
    """Look up a celestial object by name in the SkyTonight catalogue dataset.

    Returns basic object metadata (type, constellation, catalogue names) so the
    Astrodex manual-add form can be pre-filled when the entered name is known.
    """
    try:
        name = request.args.get('name', '').strip()
        if not name:
            return jsonify({'found': False})

        # get_lookup_entry requires a non-empty catalogue; searching via the
        # 'alias' key covers all catalogue names and common aliases since the
        # lookup table registers every target under alias::<normalised_name>.
        entry = skytonight_targets.get_lookup_entry('alias', name)
        if entry:
            # The dataset stores IAU abbreviations ('Cnc'); the frontend keys its
            # constellation translations on the lowercased full name.
            full_constellation = full_constellation_name(entry.get('constellation')).lower()
            return jsonify(
                {
                    'found': True,
                    'source': 'local',
                    'preferred_name': entry.get('preferred_name', ''),
                    'object_type': entry.get('object_type', ''),
                    'constellation': full_constellation,
                    'catalogue_names': entry.get('aliases', {}),
                }
            )

        # Fallback: query SIMBAD TAP to support extended catalogs (HIP, HD, SAO, TYC…)
        from observation.object_info import (
            build_catalogue_names_from_aliases,
            is_safe_identifier,
            resolve_identifier_for_catalogue_lookup,
        )

        if is_safe_identifier(name):
            simbad = resolve_identifier_for_catalogue_lookup(name)
            if simbad:
                catalogue_names = build_catalogue_names_from_aliases(name, simbad['aliases'])
                # preferred_name: SIMBAD's common name if it has one (e.g. "Vega" for
                # "* 3 Lyr"/"* alf Lyr" - mirrors SkyTonight's CommonName-first order),
                # otherwise the typed identifier if it maps to a known catalog,
                # otherwise the best sorted alias, otherwise the typed identifier as-is.
                if 'CommonName' in catalogue_names:
                    preferred_name = catalogue_names['CommonName']
                elif any(v == name for v in catalogue_names.values()):
                    preferred_name = name
                else:
                    preferred_name = simbad['aliases'][0] if simbad['aliases'] else name
                return jsonify(
                    {
                        'found': True,
                        'source': 'simbad',
                        'preferred_name': preferred_name,
                        'object_type': simbad['object_type'],
                        'constellation': simbad['constellation'],
                        'catalogue_names': catalogue_names,
                    }
                )

        return jsonify({'found': False})
    except Exception as e:
        logger.error(f"Error in catalogue lookup: {e}")
        return jsonify({'error': 'Internal server error'}), 500
