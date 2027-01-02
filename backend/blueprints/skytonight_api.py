"""
SkyTonight API Blueprint
All /api/skytonight/* and /api/catalogues routes, plus the payload-builder helpers.
"""

import json
import os
import re
from datetime import UTC, date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from flask import Blueprint, jsonify, request, send_from_directory

from astroweather import moon_calendar
from cache import cache_store
from equipment import equipment_profiles, exposure_math
from equipment import framing as equipment_framing
from observation import (
    astrodex,
    beginner_catalog,
    object_info,
    plan_my_night,
    sky_framing,
    visibility_calendar,
    visibility_heatmap,
    wishlist,
)
from skytonight import alttime_context, skytonight_targets, tns_client, transients, transients_tonight
from skytonight.skytonight_calculator import (
    compute_alttime_on_demand,
    compute_comet_alttime_on_demand,
    compute_target_debug,
    degrees_to_dms,
    hours_to_hms,
    load_calculation_results,
)
from skytonight.skytonight_scheduler_manager import (
    _run_skytonight_refresh,
    get_remote_skytonight_scheduler_status,
    get_skytonight_scheduler_for_api,
)
from skytonight.skytonight_storage import (
    alttime_file_if_present,
    alttime_file_name,
    ensure_skytonight_directories,
    get_alttime_dir,
    get_bodies_results_file,
    get_comets_results_file,
    get_dso_results_file,
    get_skymap_file,
    has_bodies_results,
    has_calculation_results,
    has_comets_results,
    has_dso_results,
    list_alttime_files,
)
from skytonight.skytonight_storage import (
    get_scheduler_trigger_file as get_skytonight_scheduler_trigger_file,
)
from utils import load_json_file, moon_filter_advice
from utils import normalize_catalogue_key as _normalize_catalogue_key
from utils.auth import admin_required, get_current_user, login_required, user_manager
from utils.constants import (
    OUTPUT_DIR,
    SKYTONIGHT_CALCULATION_LOG_FILE,
)
from utils.constellation_names import full_constellation_name
from utils.json_file_cache import load_shared_json
from utils.logging_config import get_logger
from utils.repo_config import (
    get_active_location,
    get_install_default_location,
    get_locations_for_user,
    load_config,
)

logger = get_logger(__name__)

skytonight_bp = Blueprint('skytonight', __name__)

# ---------------------------------------------------------------------------
# Shared helpers
# ---------------------------------------------------------------------------


def _skytonight_request_location() -> dict[str, Any]:
    """The location preset SkyTonight endpoints serve for this request.

    v1.2: the nightly calculation runs once per scheduler location, so every
    endpoint resolves the requesting user's *active* preset and reads that
    location's result files. Overlays (horizon lines, timezone) come from the
    same preset, keeping them consistent with the served data.
    """
    config = load_config()
    try:
        user = get_current_user()
    except RuntimeError:
        user = None  # outside a request context (direct calls in tests/tools)
    return get_active_location(config, user)


def _skytonight_request_location_override(location_id: str | None) -> dict[str, Any]:
    """Resolve the location preset for this request, optionally pinned to *location_id*.

    Used by endpoints that need to read a specific location's result files regardless
    of the viewer's currently active preset (e.g. Plan My Night reading altitude-time
    data for the location a plan was pinned to at creation - see plan_my_night.py's
    'Pinned at creation' comment). Falls back to the requester's active preset when
    *location_id* is empty or the user has no access to it, so a stale/foreign id
    can't be used to probe another location's data.
    """
    config = load_config()
    try:
        user = get_current_user()
    except RuntimeError:
        user = None  # outside a request context (direct calls in tests/tools)

    if location_id:
        accessible = {loc['id']: loc for loc in get_locations_for_user(config, user)}
        if location_id in accessible:
            return accessible[location_id]

    return get_active_location(config, user)


def _target_attr(
    target: object, key: str, default: dict[str, Any] | int | str | None = None
) -> float | list[str] | str | dict[str, Any] | None:
    if isinstance(target, dict):
        return target.get(key, default)
    return getattr(target, key, default)


def _target_catalogue_names(target: object) -> dict[str, str]:
    value = _target_attr(target, 'catalogue_names', {})
    return value if isinstance(value, dict) else {}


def _get_catalogue_alias_payload(catalogue: str, item_name: str) -> tuple[Any, ...]:
    """Return alias group metadata for a catalogue item."""
    if not catalogue or not item_name:
        return '', {}

    entry = skytonight_targets.get_lookup_entry(catalogue, item_name)
    if not isinstance(entry, dict):
        return '', {}

    group_id = str(entry.get('group_id', '') or '')
    aliases = entry.get('aliases', {})
    if not isinstance(aliases, dict):
        aliases = {}

    return group_id, aliases


def _preload_wishlist_index(user_id: str, username: str) -> set[Any]:
    """Every identifier the user's wishlist covers, as one set for batch annotation."""
    data = wishlist.load_user_wishlist(user_id, username)
    return wishlist.build_wishlist_index(data.get('items', []))


def _preload_all_current_plan_entries(user_id: str, username: str) -> list[Any]:
    """Aggregate entries from all current (non-previous) plans for a user across all combinations."""
    all_entries: list[Any] = []
    seen_ids: set[Any] = set()
    for cid in plan_my_night.list_user_plan_combination_ids(user_id):
        try:
            payload = plan_my_night.load_user_plan(user_id, username, combination_id=cid)
            plan_obj = payload.get('plan')
            if not isinstance(plan_obj, dict):
                continue
            if plan_my_night.get_plan_state(plan_obj) != 'current':
                continue
            for entry in plan_obj.get('entries', []):
                eid = entry.get('id')
                if eid and eid not in seen_ids:
                    all_entries.append(entry)
                    seen_ids.add(eid)
        except Exception:
            pass  # malformed plan file for this user/combination, skip it
    return all_entries


def _resolve_source_catalogue(catalogue_names: dict[str, str], display_name: str) -> str:
    """Pick the catalogue label that matches the chosen display name."""
    if not isinstance(catalogue_names, dict) or not catalogue_names:
        return 'SkyTonight'

    normalized_display = skytonight_targets.normalize_object_name(display_name)
    if normalized_display:
        for catalogue_label, catalogue_value in catalogue_names.items():
            if skytonight_targets.normalize_object_name(catalogue_value) == normalized_display:
                return str(catalogue_label)

    return str(next(iter(catalogue_names.keys()), 'SkyTonight'))


def _annotate_skytonight_item(
    item: dict[str, Any],
    user_id: str,
    username: str,
    source_catalogue: str,
    plan_state: str,
    _preloaded_astrodex: dict[str, Any] | None = None,
    _preloaded_plan_entries: list[Any] | None = None,
    _preloaded_wishlist: set[Any] | None = None,
) -> None:
    """Annotate a single item with astrodex / plan-my-night / wishlist presence flags.

    When *_preloaded_astrodex*, *_preloaded_plan_entries* and *_preloaded_wishlist* are
    supplied the function uses those already-loaded structures instead of reading the
    user files from disk again, which is critical for batch annotation (e.g. 1 000 DSO
    rows in one API call). Every batch call site preloads all three.
    """
    item_name = str(item.get('target name') or item.get('name') or item.get('id') or '').strip()
    if item_name:
        if _preloaded_astrodex is not None:
            item['in_astrodex'] = astrodex.is_item_in_preloaded_astrodex(
                _preloaded_astrodex, item_name, source_catalogue
            )
        else:
            item['in_astrodex'] = astrodex.is_item_in_astrodex(user_id, item_name, source_catalogue)

        if _preloaded_plan_entries is not None:
            item['in_plan_my_night'] = plan_my_night.is_target_in_entries(
                _preloaded_plan_entries, source_catalogue, item_name
            )
        else:
            item['in_plan_my_night'] = plan_my_night.is_target_in_current_plan(
                user_id, username, source_catalogue, item_name
            )

        group_id, aliases = _get_catalogue_alias_payload(source_catalogue, item_name)
        item['catalogue_group_id'] = group_id
        item['catalogue_aliases'] = aliases
        index = _preloaded_wishlist if _preloaded_wishlist is not None else _preload_wishlist_index(user_id, username)
        item['in_wishlist'] = wishlist.is_target_in_index(index, item_name, group_id, aliases)
    else:
        item['in_astrodex'] = False
        item['in_plan_my_night'] = False
        item['in_wishlist'] = False
        item['catalogue_group_id'] = ''
        item['catalogue_aliases'] = {}
    item['plan_state'] = plan_state


def _alttime_json_path(target_id: str, location_id: str | None = None) -> str:
    """Return absolute path for a target's altitude-time JSON file (per location)."""
    return os.path.normpath(os.path.join(get_alttime_dir(location_id), alttime_file_name(target_id)))


# ---------------------------------------------------------------------------
# Payload builders
# ---------------------------------------------------------------------------


def _build_skytonight_reports_payload(catalogue: str | None, user_id: str, username: str) -> dict[str, Any]:
    """Build the SkyTonight reports payload served to the frontend.

    When the scheduler has already computed a calculation results cache (i.e.
    :func:`~skytonight_storage.has_calculation_results` returns True) the data
    is served from that pre-computed file.  This contains per-target
    visibility metrics and AstroScore computed for tonight.

    When no cache exists yet (first startup before the scheduler ran) the
    function falls back to the static targets dataset so the frontend always
    gets something useful.
    """
    plan_payload = plan_my_night.get_plan_with_timeline(user_id, username)
    plan_state = plan_payload.get('state', 'none')
    location_id = _skytonight_request_location().get('id')
    # Read once: the rows are annotated one by one, up to a few thousands of them
    preloaded: dict[str, Any] = {
        '_preloaded_astrodex': astrodex.load_user_astrodex(user_id),
        '_preloaded_plan_entries': _preload_all_current_plan_entries(user_id, username),
        '_preloaded_wishlist': _preload_wishlist_index(user_id, username),
    }

    base_result: dict[str, Any] = {
        'report': [],
        'bodies': [],
        'comets': [],
    }

    # --- Prefer calculation results cache (scheduler-computed) ---
    if has_calculation_results(location_id):
        calc = load_calculation_results(location_id)
        night_meta = calc.get('metadata', {})
        alttime_files = list_alttime_files(get_alttime_dir(location_id))

        base_result['night_metadata'] = night_meta

        max_deep_sky_rows = 1000 if not catalogue else 4000
        deep_sky_rows = 0

        for calc_item in calc.get('deep_sky', []):
            if deep_sky_rows >= max_deep_sky_rows:
                break

            # Catalogue filter
            calc_catalogue_names: dict[str, str] = calc_item.get('catalogue_names', {})
            if catalogue:
                display_name = str(calc_catalogue_names.get(catalogue, '') or '').strip()
                if not display_name:
                    continue
                source_catalogue = catalogue
            else:
                display_name = str(calc_item.get('preferred_name', '') or '').strip()
                source_catalogue = _resolve_source_catalogue(calc_catalogue_names, display_name)

            preferred_display_name = str(calc_item.get('preferred_name', '') or '').strip() or display_name
            canonical_id = (
                str(calc_catalogue_names.get('OpenNGC') or calc_catalogue_names.get('OpenIC') or '').strip()
                or preferred_display_name
            )

            observation = calc_item.get('observation', {})
            const_abbr = calc_item.get('constellation', '')
            const_full = full_constellation_name(const_abbr)
            ra_hms = observation.get('ra_hms', '')
            dec_dms = observation.get('dec_dms', '')
            row: dict[str, Any] = {
                'id': canonical_id,
                'target name': preferred_display_name,
                'type': calc_item.get('object_type', ''),
                'constellation': const_full,
                'mag': calc_item.get('magnitude'),
                'size': calc_item.get('size_arcmin'),
                'foto': calc_item.get('astro_score'),
                'difficulty': calc_item.get('difficulty'),
                'difficulty_score': calc_item.get('difficulty_score'),
                'fraction of time observable': observation.get('observable_fraction'),
                'altitude': observation.get('max_altitude'),
                'azimuth': observation.get('azimuth'),
                'observable_hours': observation.get('observable_hours'),
                'right ascension': ra_hms,
                'declination': dec_dms,
                'hmsdms': f"{ra_hms} / {dec_dms}" if ra_hms and dec_dms else None,
                'meridian transit': observation.get('meridian_transit'),
                'antimeridian transit': observation.get('antimeridian_transit'),
                'catalogue_names': calc_catalogue_names,
                'alttime_file': alttime_file_if_present(calc_item.get('target_id', ''), alttime_files),
                'source_type': 'calculated',
                'plan_state': plan_state,
            }
            _annotate_skytonight_item(row, user_id, username, source_catalogue, plan_state, **preloaded)
            base_result['report'].append(row)
            deep_sky_rows += 1

        for calc_item in calc.get('bodies', []):
            observation = calc_item.get('observation', {})
            ra_hms = observation.get('ra_hms', '')
            dec_dms = observation.get('dec_dms', '')
            meridian_transit = observation.get('meridian_transit')
            row = {
                'target name': calc_item.get('preferred_name', ''),
                'type': calc_item.get('object_type', ''),
                'visual magnitude': calc_item.get('magnitude'),
                'foto': calc_item.get('astro_score'),
                'altitude': observation.get('max_altitude'),
                'azimuth': observation.get('azimuth'),
                'max altitude time': observation.get('max_altitude_time'),
                'meridian transit': meridian_transit,
                'antimeridian transit': observation.get('antimeridian_transit'),
                'right ascension': ra_hms,
                'declination': dec_dms,
                'hmsdms': f"{ra_hms} / {dec_dms}" if ra_hms and dec_dms else None,
                'observable_hours': observation.get('observable_hours'),
                'solar elongation': calc_item.get('solar_elongation_deg'),
                'alttime_file': alttime_file_if_present(calc_item.get('target_id', ''), alttime_files),
                'source_type': 'calculated',
                'plan_state': plan_state,
            }
            _annotate_skytonight_item(row, user_id, username, 'Bodies', plan_state, **preloaded)
            base_result['bodies'].append(row)

        for calc_item in calc.get('comets', []):
            observation = calc_item.get('observation', {})
            metadata = calc_item.get('metadata', {})
            if not isinstance(metadata, dict):
                metadata = {}
            ra_hms = observation.get('ra_hms', '')
            dec_dms = observation.get('dec_dms', '')
            row = {
                'target name': calc_item.get('preferred_name', ''),
                'type': calc_item.get('object_type', ''),
                'visual magnitude': calc_item.get('magnitude'),
                'absolute magnitude': metadata.get('absolute_magnitude'),
                'q': metadata.get('perihelion_date', ''),
                'foto': calc_item.get('astro_score'),
                'altitude': observation.get('max_altitude'),
                'azimuth': observation.get('azimuth'),
                'distance earth au': metadata.get('distance_earth_au'),
                'distance sun au': metadata.get('distance_sun_au'),
                'rise time': observation.get('rise_time'),
                'set time': observation.get('set_time'),
                'meridian transit': observation.get('meridian_transit'),
                'antimeridian transit': observation.get('antimeridian_transit'),
                'right ascension': ra_hms,
                'declination': dec_dms,
                'hmsdms': f"{ra_hms} / {dec_dms}" if ra_hms and dec_dms else None,
                'observable_hours': observation.get('observable_hours'),
                'alttime_file': alttime_file_if_present(calc_item.get('target_id', ''), alttime_files),
                'source_type': 'calculated',
                'plan_state': plan_state,
            }
            _annotate_skytonight_item(row, user_id, username, 'Comets', plan_state, **preloaded)
            base_result['comets'].append(row)

        base_result['report_truncated'] = len(base_result['report']) >= max_deep_sky_rows
        base_result['report_limit'] = max_deep_sky_rows
        return base_result

    # --- Fallback: static targets dataset (no calculations yet) ---
    dataset = skytonight_targets.load_targets_dataset()
    targets = dataset.get('targets', []) if isinstance(dataset, dict) else []
    if not targets:
        logger.info('SkyTonight dataset is empty; returning empty payload and relying on scheduler refresh')

    max_deep_sky_rows = 1000 if not catalogue else 4000
    skip_deep_sky_annotations = catalogue is None
    deep_sky_rows = 0

    for target in targets:
        category = str(_target_attr(target, 'category', '') or '').strip()
        preferred_name = str(_target_attr(target, 'preferred_name', '') or '').strip()
        object_type = str(_target_attr(target, 'object_type', '') or '').strip()
        constellation = str(_target_attr(target, 'constellation', '') or '').strip()
        magnitude = _target_attr(target, 'magnitude', None)
        catalogue_names = _target_catalogue_names(target)
        metadata = _target_attr(target, 'metadata', {})
        if not isinstance(metadata, dict):
            metadata = {}

        if category == 'deep_sky':
            if deep_sky_rows >= max_deep_sky_rows:
                continue

            if catalogue:
                display_name = str(catalogue_names.get(catalogue, '') or '').strip()
                if not display_name:
                    continue
                source_catalogue = catalogue
            else:
                display_name = preferred_name
                source_catalogue = _resolve_source_catalogue(catalogue_names, display_name)

            const_full = full_constellation_name(constellation)
            row = {
                'id': display_name,
                'target name': display_name,
                'type': object_type,
                'constellation': const_full,
                'mag': magnitude,
                'size': _target_attr(target, 'size_arcmin', None),
                'foto': None,
                'alttime_file': '',
                'source_type': 'dataset',
            }
            if skip_deep_sky_annotations:
                row['in_astrodex'] = False
                row['in_plan_my_night'] = False
                row['catalogue_group_id'] = ''
                row['catalogue_aliases'] = {}
                row['plan_state'] = plan_state
            else:
                _annotate_skytonight_item(row, user_id, username, source_catalogue, plan_state, **preloaded)
            base_result['report'].append(row)
            deep_sky_rows += 1
            continue

        if category == 'bodies':
            row = {
                'target name': preferred_name,
                'type': object_type,
                'visual magnitude': magnitude,
                'foto': None,
                'alttime_file': '',
                'source_type': 'dataset',
            }
            _annotate_skytonight_item(row, user_id, username, 'Bodies', plan_state, **preloaded)
            base_result['bodies'].append(row)
            continue

        if category == 'comets':
            row = {
                'target name': preferred_name,
                'type': object_type,
                'visual magnitude': magnitude,
                'q': metadata.get('perihelion_date', ''),
                'alttime_file': '',
                'source_type': 'dataset',
            }
            _annotate_skytonight_item(row, user_id, username, 'Comets', plan_state, **preloaded)
            base_result['comets'].append(row)

    base_result['report_truncated'] = len(base_result['report']) >= max_deep_sky_rows
    base_result['report_limit'] = max_deep_sky_rows
    return base_result


def _build_bodies_section_payload(user_id: str, username: str) -> dict[str, Any]:
    """Build the Solar system bodies payload for the reactive UI section."""
    plan_payload = plan_my_night.get_plan_with_timeline(user_id, username)
    plan_state = plan_payload.get('state', 'none')
    location_id = _skytonight_request_location().get('id')

    # Pre-load user data once to avoid N×file-reads inside the per-item annotation loop.
    _preloaded_astrodex = astrodex.load_user_astrodex(user_id)
    _preloaded_plan_entries: list[Any] = _preload_all_current_plan_entries(user_id, username)
    _preloaded_wishlist: set[Any] = _preload_wishlist_index(user_id, username)

    if has_bodies_results(location_id):
        data = load_json_file(get_bodies_results_file(location_id), default={})
        alttime_files = list_alttime_files(get_alttime_dir(location_id))
        rows = []
        for calc_item in data.get('bodies', []):
            observation = calc_item.get('observation', {})
            ra_hms = observation.get('ra_hms', '')
            dec_dms = observation.get('dec_dms', '')
            row: dict[str, Any] = {
                'target name': calc_item.get('preferred_name', ''),
                'type': calc_item.get('object_type', ''),
                'visual magnitude': calc_item.get('magnitude'),
                'foto': calc_item.get('astro_score'),
                'altitude': observation.get('max_altitude'),
                'azimuth': observation.get('azimuth'),
                'max altitude time': observation.get('max_altitude_time'),
                'meridian transit': observation.get('meridian_transit'),
                'antimeridian transit': observation.get('antimeridian_transit'),
                'right ascension': ra_hms,
                'declination': dec_dms,
                'hmsdms': f"{ra_hms} / {dec_dms}" if ra_hms and dec_dms else None,
                'solar elongation': calc_item.get('solar_elongation_deg'),
                'observable_hours': observation.get('observable_hours'),
                'alttime_file': alttime_file_if_present(calc_item.get('target_id', ''), alttime_files),
                'source_type': 'calculated',
                'plan_state': plan_state,
            }
            _annotate_skytonight_item(
                row,
                user_id,
                username,
                'Bodies',
                plan_state,
                _preloaded_astrodex=_preloaded_astrodex,
                _preloaded_plan_entries=_preloaded_plan_entries,
                _preloaded_wishlist=_preloaded_wishlist,
            )
            rows.append(row)
        return {
            'bodies': rows,
            'night_metadata': data.get('metadata', {}),
            'available': True,
            'in_progress': bool(data.get('metadata', {}).get('in_progress', False)),
            'source_type': 'calculated',
        }

    # Fallback: static dataset
    dataset = skytonight_targets.load_targets_dataset()
    rows = []
    for target in dataset.get('targets', []) if isinstance(dataset, dict) else []:
        if str(_target_attr(target, 'category', '') or '') != 'bodies':
            continue
        preferred_name = str(_target_attr(target, 'preferred_name', '') or '')
        row = {
            'target name': preferred_name,
            'type': str(_target_attr(target, 'object_type', '') or ''),
            'visual magnitude': _target_attr(target, 'magnitude', None),
            'foto': None,
            'alttime_file': '',
            'source_type': 'dataset',
        }
        _annotate_skytonight_item(
            row,
            user_id,
            username,
            'Bodies',
            plan_state,
            _preloaded_astrodex=_preloaded_astrodex,
            _preloaded_plan_entries=_preloaded_plan_entries,
            _preloaded_wishlist=_preloaded_wishlist,
        )
        rows.append(row)
    return {
        'bodies': rows,
        'night_metadata': {},
        'available': bool(rows),
        'in_progress': False,
        'source_type': 'dataset',
    }


def _build_comets_section_payload(user_id: str, username: str) -> dict[str, Any]:
    """Build the comets payload for the reactive UI section."""
    plan_payload = plan_my_night.get_plan_with_timeline(user_id, username)
    plan_state = plan_payload.get('state', 'none')
    location_id = _skytonight_request_location().get('id')

    # Pre-load user data once to avoid N×file-reads inside the per-item annotation loop.
    _preloaded_astrodex = astrodex.load_user_astrodex(user_id)
    _preloaded_plan_entries: list[Any] = _preload_all_current_plan_entries(user_id, username)
    _preloaded_wishlist: set[Any] = _preload_wishlist_index(user_id, username)

    if has_comets_results(location_id):
        data = load_json_file(get_comets_results_file(location_id), default={})
        alttime_files = list_alttime_files(get_alttime_dir(location_id))
        rows = []
        for calc_item in data.get('comets', []):
            observation = calc_item.get('observation', {})
            metadata = calc_item.get('metadata', {})
            if not isinstance(metadata, dict):
                metadata = {}
            ra_hms = observation.get('ra_hms', '')
            dec_dms = observation.get('dec_dms', '')
            row: dict[str, Any] = {
                'target name': calc_item.get('preferred_name', ''),
                'type': calc_item.get('object_type', ''),
                'visual magnitude': calc_item.get('magnitude'),
                'absolute magnitude': metadata.get('absolute_magnitude'),
                'q': metadata.get('perihelion_date', ''),
                'foto': calc_item.get('astro_score'),
                'altitude': observation.get('max_altitude'),
                'azimuth': observation.get('azimuth'),
                'distance earth au': metadata.get('distance_earth_au'),
                'distance sun au': metadata.get('distance_sun_au'),
                'rise time': observation.get('rise_time'),
                'set time': observation.get('set_time'),
                'meridian transit': observation.get('meridian_transit'),
                'antimeridian transit': observation.get('antimeridian_transit'),
                'right ascension': ra_hms,
                'declination': dec_dms,
                'hmsdms': f"{ra_hms} / {dec_dms}" if ra_hms and dec_dms else None,
                'observable_hours': observation.get('observable_hours'),
                'alttime_file': alttime_file_if_present(calc_item.get('target_id', ''), alttime_files),
                'source_type': 'calculated',
                'plan_state': plan_state,
            }
            _annotate_skytonight_item(
                row,
                user_id,
                username,
                'Comets',
                plan_state,
                _preloaded_astrodex=_preloaded_astrodex,
                _preloaded_plan_entries=_preloaded_plan_entries,
                _preloaded_wishlist=_preloaded_wishlist,
            )
            rows.append(row)
        return {
            'comets': rows,
            'night_metadata': data.get('metadata', {}),
            'available': True,
            'in_progress': bool(data.get('metadata', {}).get('in_progress', False)),
            'source_type': 'calculated',
        }

    # Fallback: static dataset
    dataset = skytonight_targets.load_targets_dataset()
    rows = []
    for target in dataset.get('targets', []) if isinstance(dataset, dict) else []:
        if str(_target_attr(target, 'category', '') or '') != 'comets':
            continue
        preferred_name = str(_target_attr(target, 'preferred_name', '') or '')
        meta_t = _target_attr(target, 'metadata', {})
        if not isinstance(meta_t, dict):
            meta_t = {}
        row = {
            'target name': preferred_name,
            'type': str(_target_attr(target, 'object_type', '') or ''),
            'visual magnitude': _target_attr(target, 'magnitude', None),
            'q': meta_t.get('perihelion_date', ''),
            'foto': None,
            'alttime_file': '',
            'source_type': 'dataset',
        }
        _annotate_skytonight_item(
            row,
            user_id,
            username,
            'Comets',
            plan_state,
            _preloaded_astrodex=_preloaded_astrodex,
            _preloaded_plan_entries=_preloaded_plan_entries,
            _preloaded_wishlist=_preloaded_wishlist,
        )
        rows.append(row)
    return {
        'comets': rows,
        'night_metadata': {},
        'available': bool(rows),
        'in_progress': False,
        'source_type': 'dataset',
    }


def _clamp_optional_float(value: Any, low: float, high: float) -> float | None:
    """Parse a query-param float and clamp it to [low, high]; None on any bad value."""
    if value in (None, ''):
        return None
    try:
        return max(low, min(high, float(value)))
    except TypeError, ValueError:
        return None


def _clamp_optional_hour(value: Any) -> int | None:
    """Parse an integer local hour (0-23) query param; None on any bad value."""
    if value in (None, ''):
        return None
    try:
        return int(value) % 24
    except TypeError, ValueError:
        return None


def _parse_dso_advanced_filters(args: Any, constraints: dict[str, Any]) -> dict[str, Any]:
    """Parse and clamp the advanced DSO filter query params (v1.4).

    Malformed values are dropped (treated as "not set") rather than 400-ing the
    whole table. ``size_band`` is the configured size constraint, echoed back so
    the UI can show "within your configured N-M arcmin".
    """
    band_min = float(constraints.get('size_constraint_min', 0) or 0.0)
    band_max = float(constraints.get('size_constraint_max', 300) or 300.0)
    return {
        'size_min': _clamp_optional_float(args.get('size_min'), 0.0, 100000.0),
        'size_max': _clamp_optional_float(args.get('size_max'), 0.0, 100000.0),
        'sb_max': _clamp_optional_float(args.get('sb_max'), -50.0, 50.0),
        'alt_window_min_deg': _clamp_optional_float(args.get('alt_window_min_deg'), 0.0, 90.0),
        'alt_window_start': _clamp_optional_hour(args.get('alt_window_start')),
        'alt_window_end': _clamp_optional_hour(args.get('alt_window_end')),
        'combination_id': (args.get('combination_id') or '').strip() or None,
        'fov_fit': str(args.get('fov_fit', '')).lower() in ('1', 'true', 'yes'),
        'max_integration_h': _clamp_optional_float(args.get('max_integration_h'), 0.1, 10000.0),
        'moon_suited': str(args.get('moon_suited', '')).lower() in ('1', 'true', 'yes'),
        'size_band': [band_min, band_max],
    }


def _dso_advanced_filters_active(filters: dict[str, Any] | None) -> bool:
    if not filters:
        return False
    return any(
        filters.get(key) not in (None, False)
        for key in (
            'size_min',
            'size_max',
            'sb_max',
            'alt_window_min_deg',
            'fov_fit',
            'max_integration_h',
            'moon_suited',
        )
    )


def _dso_advanced_filters_need_calculation(filters: dict[str, Any] | None) -> bool:
    """True when an active advanced filter can only run against scheduler-computed data.

    The static-dataset fallback (no nightly calculation yet for the active location)
    can only honour the angular-size filter; surface brightness, altitude window, FOV
    fit and integration time all need fields that only the calculated payload carries.
    Surfaced to the UI so those filters are not silently reported as applied.
    """
    if not filters:
        return False
    return any(
        filters.get(key) not in (None, False)
        for key in ('sb_max', 'alt_window_min_deg', 'fov_fit', 'max_integration_h', 'moon_suited')
    )


def _resolve_combination_optics(user_id: str, combination_id: str) -> dict[str, Any] | None:
    """Resolve one combination (own or shared) to the optics the FOV / integration filters need.

    Mirrors ``_recommend_combinations_for_target``: effective focal length / ratio from the
    telescope, or the combination's own lens fields for a camera-only setup. The guide camera
    is never part of FOV math.
    """
    if not combination_id:
        return None
    combo = equipment_profiles.get_combination(user_id, combination_id)
    if combo is None:
        combo = next(
            (c for c in equipment_profiles.load_all_shared_combinations(user_id) if c.get('id') == combination_id),
            None,
        )
    if combo is None:
        return None

    telescopes_by_id, cameras_by_id = equipment_profiles.index_telescopes_and_cameras(user_id)
    telescope = telescopes_by_id.get(combo.get('telescope_id') or '')
    camera = cameras_by_id.get(combo.get('camera_id') or '')

    if telescope:
        focal_length = _to_float(telescope.get('effective_focal_length')) or _to_float(telescope.get('focal_length_mm'))
        focal_ratio = _to_float(telescope.get('effective_focal_ratio')) or _to_float(
            telescope.get('native_focal_ratio')
        )
    else:
        focal_length = _to_float(combo.get('lens_focal_length_mm'))
        focal_ratio = _to_float(combo.get('lens_focal_ratio'))

    if not focal_length or not focal_ratio:
        return None

    optics: dict[str, Any] = {
        'combination_id': combination_id,
        'combination_name': str(combo.get('name') or ''),
        'focal_length_mm': focal_length,
        'focal_ratio': focal_ratio,
        'fov_h_arcmin': None,
        'fov_v_arcmin': None,
        'pixel_size_um': None,
        'quantum_efficiency': None,
    }
    if camera:
        sensor_w = _to_float(camera.get('sensor_width_mm'))
        sensor_h = _to_float(camera.get('sensor_height_mm'))
        pixel = _to_float(camera.get('pixel_size_um'))
        optics['pixel_size_um'] = pixel
        optics['quantum_efficiency'] = _camera_qe_fraction(camera)
        if sensor_w and sensor_h and pixel:
            try:
                fov = equipment_profiles.calculate_fov(focal_length, sensor_w, sensor_h, pixel)
                optics['fov_h_arcmin'] = round(fov.horizontal_fov_deg * 60.0, 2)
                optics['fov_v_arcmin'] = round(fov.vertical_fov_deg * 60.0, 2)
            except TypeError, ValueError, ZeroDivisionError:
                # Malformed sensor/optics numbers: leave fov_*_arcmin as None so the
                # "fits my sensor" filter treats this combination's FOV as unknown
                # (a missing FOV never excludes a row) rather than 500-ing the table.
                pass
    return optics


def _dso_row_passes_advanced_filters(
    row: dict[str, Any],
    calc_item: dict[str, Any],
    filters: dict[str, Any],
    optics: dict[str, Any] | None,
    bortle: float | None,
    sqm: float | None,
) -> bool:
    """Apply the v1.4 advanced filters to one calculated DSO row.

    Annotates the row with ``surface_brightness``, ``fov_fit`` and ``est_integration_h``
    (any of which may be ``None`` = unknown), and returns False when the row is
    definitively excluded by an active filter. A missing input never excludes a row -
    the value is surfaced as ``None`` and the UI shows it as unknown.
    """
    size = _to_float(calc_item.get('size_arcmin'))
    surface_brightness = _to_float(calc_item.get('surface_brightness'))
    row['surface_brightness'] = surface_brightness

    # --- Angular size (view filter inside the configured band) ---
    if filters.get('size_min') is not None and size is not None and size < filters['size_min']:
        return False
    if filters.get('size_max') is not None and size is not None and size > filters['size_max']:
        return False

    # --- Surface brightness threshold (higher magnitude number = fainter) ---
    if filters.get('sb_max') is not None and surface_brightness is not None and surface_brightness > filters['sb_max']:
        return False

    # --- Best altitude window ---
    window_min = filters.get('alt_window_min_deg')
    if window_min is not None:
        start = filters.get('alt_window_start')
        end = filters.get('alt_window_end')
        hourly = {entry.get('h'): entry.get('alt') for entry in calc_item.get('hourly_altitude', []) or []}
        if start is not None and end is not None and hourly:
            window_hours = (
                list(range(start, end + 1)) if start <= end else list(range(start, 24)) + list(range(0, end + 1))
            )
            present = [hourly[h] for h in window_hours if h in hourly]
            if not present or any(alt is None or alt < window_min for alt in present):
                return False

    # --- FOV fit + estimated minimum integration time (need a combination) ---
    fits: bool | None = None
    fill_pct: float | None = None
    est_integration_h: float | None = None
    if optics is not None:
        min_fov_arcmin = None
        if optics.get('fov_h_arcmin') and optics.get('fov_v_arcmin'):
            min_fov_arcmin = min(optics['fov_h_arcmin'], optics['fov_v_arcmin'])
        if size is not None and min_fov_arcmin:
            fill_pct = round(size / min_fov_arcmin, 3)
            fits = fill_pct <= 1.0

        est_integration_h = exposure_math.estimate_min_integration_hours(
            surface_brightness,
            optics.get('focal_length_mm'),
            optics.get('focal_ratio'),
            optics.get('pixel_size_um'),
            bortle=bortle,
            quantum_efficiency=optics.get('quantum_efficiency'),
            sqm=sqm,
        )
        if est_integration_h is not None:
            est_integration_h = round(est_integration_h, 1)

        row['fov_fit'] = {'fits': fits, 'fill_pct': fill_pct}
        row['est_integration_h'] = est_integration_h

        if filters.get('fov_fit') and fits is False:
            return False
        if (
            filters.get('max_integration_h') is not None
            and est_integration_h is not None
            and est_integration_h > filters['max_integration_h']
        ):
            return False

    return True


# How far ahead the Moon advice looks for the next moonless night: one lunation plus margin.
_NEXT_MOONLESS_SEARCH_DAYS = 35
# Local hour a night's Moon is sampled at: the same 23:00 as the phase calendar and the
# Moon planner, so the advice's "next moonless night" matches the calendar's dark cells.
_MOON_SAMPLE_HOUR = 23


# Without the calculation's night window, a local time before this hour still belongs to
# the night that began the evening before (observers are still out after midnight)
_NIGHT_ROLLOVER_HOUR = 6


def _location_tz(timezone: str | None) -> ZoneInfo:
    try:
        return ZoneInfo(str(timezone or 'UTC'))
    except Exception:
        return ZoneInfo('UTC')


def _observing_night_date(tz: ZoneInfo, night_metadata: dict[str, Any] | None = None) -> date:
    """The local date of tonight's night, named after its evening.

    While the SkyTonight calculation's night is in progress, its evening's date; otherwise
    the calendar date, the day before until ``_NIGHT_ROLLOVER_HOUR``.
    """
    now = datetime.now(tz)
    metadata = night_metadata or {}
    try:
        start = datetime.fromisoformat(str(metadata['night_start']))
        end = datetime.fromisoformat(str(metadata['night_end']))
        if start.tzinfo is not None and end.tzinfo is not None and start <= now <= end:
            return start.astimezone(tz).date()
    except KeyError, TypeError, ValueError:
        pass
    if now.hour < _NIGHT_ROLLOVER_HOUR:
        return (now - timedelta(days=1)).date()
    return now.date()


def _tonight_moon_context(
    location: dict[str, Any], night_metadata: dict[str, Any] | None = None
) -> tuple[float | None, float | None, float | None]:
    """Tonight's Moon illumination (%), Moon-free astronomical-night hours and astronomical-night hours.

    Read from the location's Moon planner cache (its night dated after tonight's evening,
    also after midnight). When that cache lacks it, only the illumination of the SkyTonight
    calculation's night is known.
    """
    entry = cache_store.load_location_cache('moon_planner', location.get('id'))
    data = entry.get('data') if isinstance(entry, dict) else None
    nights = data.get('next_7_nights') if isinstance(data, dict) else None
    tonight_date = _observing_night_date(_location_tz(location.get('timezone')), night_metadata).isoformat()
    tonight = next((n for n in nights or [] if isinstance(n, dict) and n.get('date') == tonight_date), None)
    if tonight:
        return (
            _to_float((tonight.get('moon') or {}).get('illumination_percent')),
            _to_float((tonight.get('dark_hours') or {}).get('strict')),
            _to_float(tonight.get('astronomical_night_hours')),
        )
    phase = _to_float((night_metadata or {}).get('moon_phase'))
    return (phase * 100.0 if phase is not None else None), None, None


def _next_moonless_date(timezone: str | None, night_metadata: dict[str, Any] | None = None) -> str | None:
    """The first night after tonight whose Moon is below the moonless threshold, as a local date."""
    tz = _location_tz(timezone)
    tonight = _observing_night_date(tz, night_metadata)
    for offset in range(1, _NEXT_MOONLESS_SEARCH_DAYS + 1):
        day = tonight + timedelta(days=offset)
        instant = datetime(day.year, day.month, day.day, _MOON_SAMPLE_HOUR, tzinfo=tz)
        if moon_calendar.phase_at(instant)['moonless']:
            return day.isoformat()
    return None


def _combination_moon_equipment(user_id: str, combination_id: str | None) -> dict[str, Any] | None:
    """The equipment part of the Moon advice for one combination (own or shared), or None."""
    if not combination_id:
        return None
    combo = equipment_profiles.get_combination(user_id, combination_id) or next(
        (c for c in equipment_profiles.load_all_shared_combinations(user_id) if c.get('id') == combination_id),
        None,
    )
    if combo is None:
        return None
    filters_by_id = {
        str(item.get('id')): item
        for item in [
            *equipment_profiles.load_user_filters(user_id).get('items', []),
            *equipment_profiles.load_all_shared_equipment('filters', user_id),
        ]
        if isinstance(item, dict) and item.get('id')
    }
    filters = [filters_by_id[fid] for fid in combo.get('filter_ids') or [] if fid in filters_by_id]
    _, cameras = equipment_profiles.index_telescopes_and_cameras(user_id)
    camera = cameras.get(combo.get('camera_id') or '') or {}
    return {
        **moon_filter_advice.equipment_advice(filters, camera.get('sensor_type')),
        'combination_name': combo.get('name'),
    }


def _build_moon_advice(user_id: str, combination_id: str | None = None) -> dict[str, Any]:
    """Tonight's Moon advice for the requesting user's active location and, optionally, a combination."""
    location = _skytonight_request_location()
    metadata: dict[str, Any] = {}
    if has_dso_results(location.get('id')):
        metadata = load_shared_json(get_dso_results_file(location.get('id')), default={}).get('metadata', {}) or {}
    illumination, moonless_hours, night_hours = _tonight_moon_context(location, metadata)
    level = moon_filter_advice.moon_level(illumination, moonless_hours, night_hours)
    next_dark = (
        _next_moonless_date(location.get('timezone'), metadata)
        if level in (moon_filter_advice.LEVEL_MODERATE, moon_filter_advice.LEVEL_MOONLIT)
        else None
    )
    return moon_filter_advice.build_moon_advice(
        illumination,
        moonless_hours,
        night_hours,
        next_dark,
        _combination_moon_equipment(user_id, combination_id),
    )


def _build_dso_section_payload(
    catalogue: str | None,
    user_id: str,
    username: str,
    filters: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Build the deep-sky objects payload for the reactive UI section.

    ``filters`` carries the v1.4 advanced filters (angular size, surface brightness,
    altitude window, FOV fit, minimum integration time). They run here, server-side,
    *before* the ``max_rows`` truncation cut, so a filtered result set is a real
    catalogue-wide search rather than a filter over the top N by AstroScore.
    """
    plan_payload = plan_my_night.get_plan_with_timeline(user_id, username)
    plan_state = plan_payload.get('state', 'none')
    max_rows = 1000 if not catalogue else 4000
    request_location = _skytonight_request_location()
    location_id = request_location.get('id')

    filters = filters or {}
    optics = _resolve_combination_optics(user_id, filters['combination_id']) if filters.get('combination_id') else None
    location_bortle = _to_float(request_location.get('bortle'))
    location_sqm = _to_float(request_location.get('sqm'))

    # Pre-load user data once to avoid N×file-reads inside the per-item annotation loop.
    _preloaded_astrodex = astrodex.load_user_astrodex(user_id)
    _preloaded_plan_entries: list[Any] = _preload_all_current_plan_entries(user_id, username)
    _preloaded_wishlist: set[Any] = _preload_wishlist_index(user_id, username)

    if has_dso_results(location_id):
        # Shared, read-only copy: rows below are new dicts (see utils.json_file_cache).
        data = load_shared_json(get_dso_results_file(location_id), default={})
        alttime_files = list_alttime_files(get_alttime_dir(location_id))
        moon_level = None
        if filters.get('moon_suited'):
            moon_level = moon_filter_advice.moon_level(*_tonight_moon_context(request_location, data.get('metadata')))
        rows = []
        rows_added = 0
        for calc_item in data.get('deep_sky', []):
            if rows_added >= max_rows:
                break
            calc_catalogue_names: dict[str, str] = calc_item.get('catalogue_names', {})
            if catalogue:
                display_name = str(calc_catalogue_names.get(catalogue, '') or '').strip()
                if not display_name:
                    continue
                source_catalogue = catalogue
            else:
                display_name = str(calc_item.get('preferred_name', '') or '').strip()
                source_catalogue = _resolve_source_catalogue(calc_catalogue_names, display_name)

            preferred_display_name = str(calc_item.get('preferred_name', '') or '').strip() or display_name
            canonical_id = (
                str(calc_catalogue_names.get('OpenNGC') or calc_catalogue_names.get('OpenIC') or '').strip()
                or preferred_display_name
            )
            observation = calc_item.get('observation', {})
            const_abbr = calc_item.get('constellation', '')
            const_full = full_constellation_name(const_abbr)
            ra_hms = observation.get('ra_hms', '')
            dec_dms = observation.get('dec_dms', '')
            row: dict[str, Any] = {
                'id': canonical_id,
                'target name': preferred_display_name,
                'type': calc_item.get('object_type', ''),
                'constellation': const_full,
                'mag': calc_item.get('magnitude'),
                'size': calc_item.get('size_arcmin'),
                'foto': calc_item.get('astro_score'),
                'difficulty': calc_item.get('difficulty'),
                'difficulty_score': calc_item.get('difficulty_score'),
                'fraction of time observable': observation.get('observable_fraction'),
                'altitude': observation.get('max_altitude'),
                'azimuth': observation.get('azimuth'),
                'observable_hours': observation.get('observable_hours'),
                'right ascension': ra_hms,
                'declination': dec_dms,
                'hmsdms': f"{ra_hms} / {dec_dms}" if ra_hms and dec_dms else None,
                'meridian transit': observation.get('meridian_transit'),
                'antimeridian transit': observation.get('antimeridian_transit'),
                'catalogue_names': calc_catalogue_names,
                'alttime_file': alttime_file_if_present(calc_item.get('target_id', ''), alttime_files),
                'source_type': 'calculated',
                'plan_state': plan_state,
                'shooting_mode': moon_filter_advice.shooting_mode(
                    calc_item.get('object_type'), calc_item.get('source_catalogues')
                ),
            }
            # v1.4 advanced filters run here, before the max_rows cut.
            if not _dso_row_passes_advanced_filters(row, calc_item, filters, optics, location_bortle, location_sqm):
                continue
            if filters.get('moon_suited') and not moon_filter_advice.suits_tonight(
                row['shooting_mode'], moon_level, calc_item.get('moon_angular_distance')
            ):
                continue
            _annotate_skytonight_item(
                row,
                user_id,
                username,
                source_catalogue,
                plan_state,
                _preloaded_astrodex=_preloaded_astrodex,
                _preloaded_plan_entries=_preloaded_plan_entries,
                _preloaded_wishlist=_preloaded_wishlist,
            )
            rows.append(row)
            rows_added += 1
        return {
            'report': rows,
            'night_metadata': data.get('metadata', {}),
            'available': True,
            'in_progress': bool(data.get('metadata', {}).get('in_progress', False)),
            'source_type': 'calculated',
            'report_truncated': rows_added >= max_rows,
            'report_limit': max_rows,
            'advanced_filters': {
                'active': _dso_advanced_filters_active(filters),
                'size_band': filters.get('size_band'),
                'combination_id': filters.get('combination_id'),
                'combination_name': optics.get('combination_name') if optics else None,
                'combination_resolved': optics is not None,
                'moon_suited': bool(filters.get('moon_suited')),
                'moon_level': moon_level,
                'degraded_no_calculation': False,
            },
        }

    # Fallback: static dataset
    dataset = skytonight_targets.load_targets_dataset()
    rows = []
    rows_added = 0
    for target in dataset.get('targets', []) if isinstance(dataset, dict) else []:
        if str(_target_attr(target, 'category', '') or '') != 'deep_sky':
            continue
        if rows_added >= max_rows:
            break
        catalogue_names = _target_catalogue_names(target)
        preferred_name = str(_target_attr(target, 'preferred_name', '') or '').strip()
        source_catalogue = catalogue or ''
        if catalogue:
            display_name = str(catalogue_names.get(catalogue, '') or '').strip()
            if not display_name:
                continue
        else:
            display_name = preferred_name
        # Only the angular-size filter is meaningful before a calculation run:
        # surface brightness / altitude window / integration time all need the
        # scheduler-computed payload fields, which do not exist in the raw dataset.
        target_size = _to_float(_target_attr(target, 'size_arcmin', None))
        if filters.get('size_min') is not None and target_size is not None and target_size < filters['size_min']:
            continue
        if filters.get('size_max') is not None and target_size is not None and target_size > filters['size_max']:
            continue
        const = str(_target_attr(target, 'constellation', '') or '')
        const_full = full_constellation_name(const)
        row = {
            'id': display_name,
            'target name': display_name,
            'type': str(_target_attr(target, 'object_type', '') or ''),
            'constellation': const_full,
            'mag': _target_attr(target, 'magnitude', None),
            'size': _target_attr(target, 'size_arcmin', None),
            'foto': None,
            'alttime_file': '',
            'source_type': 'dataset',
            'shooting_mode': moon_filter_advice.shooting_mode(
                _target_attr(target, 'object_type', None), _target_attr(target, 'source_catalogues', None)
            ),
            'in_astrodex': False,
            'in_plan_my_night': False,
            'catalogue_group_id': '',
            'catalogue_aliases': {},
            'plan_state': plan_state,
        }
        if catalogue:
            _annotate_skytonight_item(
                row,
                user_id,
                username,
                source_catalogue,
                plan_state,
                _preloaded_astrodex=_preloaded_astrodex,
                _preloaded_plan_entries=_preloaded_plan_entries,
                _preloaded_wishlist=_preloaded_wishlist,
            )
        rows.append(row)
        rows_added += 1
    return {
        'report': rows,
        'night_metadata': {},
        'available': bool(rows),
        'in_progress': False,
        'source_type': 'dataset',
        'report_truncated': rows_added >= max_rows,
        'report_limit': max_rows,
        'advanced_filters': {
            'active': _dso_advanced_filters_active(filters),
            'size_band': filters.get('size_band'),
            'combination_id': filters.get('combination_id'),
            'combination_name': None,
            'combination_resolved': False,
            # No nightly calculation for this location yet: only the angular-size filter
            # could be applied here. Tell the UI so it does not present a surface
            # brightness / altitude-window / FOV / integration filter as if it had run.
            'degraded_no_calculation': _dso_advanced_filters_need_calculation(filters),
        },
    }


def _to_float(value: Any) -> float | None:
    try:
        if value is None or value == '':
            return None
        return float(value)
    except TypeError, ValueError:
        return None


def _camera_qe_fraction(camera: dict[str, Any]) -> float | None:
    """Camera quantum efficiency as a 0-1 fraction for ``exposure_math``.

    ``Camera.quantum_efficiency`` is stored as a percentage (0-100), which is also
    what the Exposure Calculator UI collects and divides by 100 before use. Returns
    None (so ``estimate_min_integration_hours`` falls back to its default QE) when the
    value is missing or does not land in a plausible 0-1 range after conversion.
    """
    qe_percent = _to_float(camera.get('quantum_efficiency'))
    if qe_percent is None or qe_percent <= 0:
        return None
    fraction = qe_percent / 100.0
    # Any real sensor sits well above 5%; a sub-0.05 result means the value was already
    # a fraction (or otherwise malformed), so fall back to the default QE instead.
    return fraction if 0.05 <= fraction <= 1.0 else None


def _score_in_range(value: float, min_value: float, max_value: float) -> float:
    """Return a soft score in [1, 5] where [min_value, max_value] is ideal."""
    if min_value > max_value:
        min_value, max_value = max_value, min_value
    if min_value <= value <= max_value:
        return 5.0

    span = max(max_value - min_value, 1.0)
    tolerance = span * 1.5
    distance = (min_value - value) if value < min_value else (value - max_value)
    penalty = min(distance / max(tolerance, 1.0), 1.0)
    return max(1.0, 5.0 - 4.0 * penalty)


def _ideal_focal_range(size_arcmin: float | None, object_type: str) -> tuple[float, float]:
    """Estimate a practical focal-length band from target apparent size/type."""
    if size_arcmin is not None and size_arcmin > 0:
        if size_arcmin >= 120:
            return (100.0, 350.0)
        if size_arcmin >= 60:
            return (200.0, 550.0)
        if size_arcmin >= 30:
            return (350.0, 850.0)
        if size_arcmin >= 15:
            return (600.0, 1300.0)
        if size_arcmin >= 8:
            return (900.0, 1800.0)
        return (1200.0, 3000.0)

    normalized_type = str(object_type or '').lower()
    if any(token in normalized_type for token in ['galaxy', 'planetary', 'globular']):
        return (900.0, 2200.0)
    if any(token in normalized_type for token in ['open cluster', 'asterism', 'nebula', 'cloud']):
        return (250.0, 900.0)
    return (450.0, 1400.0)


def _aperture_score(aperture_mm: float, magnitude: float | None) -> float:
    """Estimate how suitable aperture is for target brightness."""
    if magnitude is None:
        return _score_in_range(aperture_mm, 70.0, 180.0)

    faintness = max(0.0, min((magnitude - 6.0) / 6.0, 1.0))
    min_ap = 50.0 + 120.0 * faintness
    ideal_ap = 100.0 + 220.0 * faintness
    return _score_in_range(aperture_mm, min_ap, ideal_ap)


def _speed_score(f_ratio: float, object_type: str) -> float:
    normalized_type = str(object_type or '').lower()
    if any(token in normalized_type for token in ['nebula', 'open cluster', 'asterism', 'cloud']):
        if f_ratio <= 5.0:
            return 5.0
        if f_ratio <= 6.5:
            return 4.0
        if f_ratio <= 8.0:
            return 3.0
        if f_ratio <= 10.0:
            return 2.0
        return 1.0
    return 3.5


def _fov_match_score(fov_diagonal_deg: float, size_arcmin: float | None) -> float | None:
    """Score how well a combination's diagonal FOV frames the target (None if size unknown).

    A target filling roughly 10-60% of the frame's diagonal is considered a good framing;
    much smaller and the target is lost in empty sky, much larger and it gets cropped.
    """
    if size_arcmin is None or size_arcmin <= 0 or fov_diagonal_deg <= 0:
        return None
    fill_ratio = size_arcmin / (fov_diagonal_deg * 60.0)
    return _score_in_range(fill_ratio, 0.10, 0.60)


def _recommend_combinations_for_target(
    target_payload: dict[str, Any],
    combinations: list[dict[str, Any]],
    telescopes_by_id: dict[str, dict[str, Any]],
    cameras_by_id: dict[str, dict[str, Any]],
) -> list[dict[str, Any]]:
    size_arcmin = _to_float(target_payload.get('size'))
    magnitude = _to_float(target_payload.get('mag'))
    object_type = str(target_payload.get('type') or target_payload.get('object_type') or '')

    ideal_f_min, ideal_f_max = _ideal_focal_range(size_arcmin, object_type)
    recommendations: list[dict[str, Any]] = []

    for combo in combinations:
        telescope = telescopes_by_id.get(combo.get('telescope_id') or '')
        camera = cameras_by_id.get(combo.get('camera_id') or '')

        if telescope:
            aperture_mm = _to_float(telescope.get('aperture_mm'))
            focal_length = _to_float(telescope.get('effective_focal_length')) or _to_float(
                telescope.get('focal_length_mm')
            )
            f_ratio = _to_float(telescope.get('effective_focal_ratio')) or _to_float(
                telescope.get('native_focal_ratio')
            )
        else:
            # Camera-only combination (e.g. DSLR + lens on a tracker): fall back to the
            # combination's own lens fields, deriving an effective aperture so the same
            # aperture/speed scoring can still run.
            focal_length = _to_float(combo.get('lens_focal_length_mm'))
            f_ratio = _to_float(combo.get('lens_focal_ratio'))
            aperture_mm = (focal_length / f_ratio) if focal_length and f_ratio else None

        if not aperture_mm or not focal_length or not f_ratio:
            continue

        focal_score = _score_in_range(focal_length, ideal_f_min, ideal_f_max)
        aperture_sc = _aperture_score(aperture_mm, magnitude)
        speed_sc = _speed_score(f_ratio, object_type)

        fov_calculation = None
        fov_score = None
        if camera:
            try:
                sensor_width = float(camera.get('sensor_width_mm') or 0)
                sensor_height = float(camera.get('sensor_height_mm') or 0)
                pixel_size = float(camera.get('pixel_size_um') or 0)
                if sensor_width > 0 and sensor_height > 0 and pixel_size > 0:
                    fov_calculation = equipment_profiles.calculate_fov(
                        focal_length, sensor_width, sensor_height, pixel_size
                    )
                    fov_score = _fov_match_score(fov_calculation.diagonal_fov_deg, size_arcmin)
            except TypeError, ValueError, ZeroDivisionError:
                fov_calculation = None
                fov_score = None

        if fov_score is not None:
            final_raw = (0.30 * focal_score) + (0.30 * fov_score) + (0.25 * aperture_sc) + (0.15 * speed_sc)
        else:
            final_raw = (0.50 * focal_score) + (0.35 * aperture_sc) + (0.15 * speed_sc)
        final_score = int(round(max(1.0, min(5.0, final_raw))))

        recommendations.append(
            {
                'combination_id': str(combo.get('id') or ''),
                'combination_name': str(combo.get('name') or ''),
                'telescope_id': combo.get('telescope_id'),
                'telescope_name': str(telescope.get('name')) if telescope else None,
                'camera_id': combo.get('camera_id'),
                'camera_name': str(camera.get('name')) if camera else None,
                'is_camera_only': telescope is None,
                'aperture_mm': round(aperture_mm, 1),
                'effective_focal_length': round(focal_length, 1),
                'effective_focal_ratio': round(f_ratio, 2),
                'ideal_focal_min': int(ideal_f_min),
                'ideal_focal_max': int(ideal_f_max),
                'fov_diagonal_deg': round(fov_calculation.diagonal_fov_deg, 3) if fov_calculation else None,
                'image_scale_arcsec_per_px': (
                    round(fov_calculation.image_scale_arcsec_per_px, 3) if fov_calculation else None
                ),
                'sampling_classification': fov_calculation.sampling_classification if fov_calculation else None,
                'target_magnitude': round(magnitude, 2) if magnitude is not None else None,
                'target_size_arcmin': round(size_arcmin, 1) if size_arcmin is not None else None,
                'rating_1_to_5': final_score,
                'is_shared': bool(combo.get('is_shared', False)),
                'owner_username': combo.get('owner_username'),
            }
        )

    recommendations.sort(
        key=lambda row: (
            row.get('rating_1_to_5', 0),
            row.get('aperture_mm', 0),
            -abs((row.get('effective_focal_length', 0) or 0) - ((ideal_f_min + ideal_f_max) / 2.0)),
        ),
        reverse=True,
    )
    return recommendations


def _active_combinations_for_user(user_id: str) -> list[dict[str, Any]]:
    """Return the user's enabled and valid equipment combinations, own first then shared."""
    return equipment_profiles.active_combinations_for_user(user_id)


# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------


@skytonight_bp.route('/api/catalogues', methods=['GET'])
@login_required
def get_catalogues_api():
    """Get available deep-sky catalogues from SkyTonight dataset."""
    try:
        dataset = skytonight_targets.load_targets_dataset()
        targets = dataset.get('targets', []) if isinstance(dataset, dict) else []
        catalogues = set()
        for target in targets:
            category = _target_attr(target, 'category', '')
            if str(category or '').strip() != 'deep_sky':
                continue
            for catalogue_name in _target_catalogue_names(target).keys():
                cleaned = str(catalogue_name or '').strip()
                if cleaned:
                    catalogues.add(cleaned)
        return jsonify(sorted(catalogues))
    except Exception as e:
        logger.error(f"Error getting catalogues: {e}")
        return jsonify([])


@skytonight_bp.route('/api/scheduler/status', methods=['GET'])
@login_required
def scheduler_status_api():
    """Legacy scheduler endpoint mapped to SkyTonight scheduler status."""
    return skytonight_scheduler_status_api()


@skytonight_bp.route('/api/scheduler/trigger', methods=['POST'])
@admin_required
def trigger_scheduler_api():
    """Legacy scheduler endpoint mapped to SkyTonight manual trigger."""
    return trigger_skytonight_scheduler_api()


# What every signed-in account may read of the scheduler status: whether it runs, and its progress.
_SCHEDULER_STATUS_FIELDS = ('running', 'enabled', 'is_executing', 'mode', 'server_time_valid', 'worker', 'progress')
# The runs follow the twilight of the install default location: only for who can use that location.
_SCHEDULER_SCHEDULE_FIELDS = ('last_run', 'next_run', 'reason', 'server_time', 'timezone')


def _scheduler_status_for_request(status: dict[str, Any]) -> dict[str, Any]:
    """The scheduler status as the caller may read it: complete for an administrator.

    Other accounts get no error text, and of the last run only the presets they can use:
    the hours of a night tell where its location is.
    """
    user = get_current_user()
    if user is not None and user.is_admin():
        return status

    config = load_config()
    accessible_ids = {loc['id'] for loc in get_locations_for_user(config, user)}
    has_default_location = get_install_default_location(config).get('id') in accessible_ids

    fields = _SCHEDULER_STATUS_FIELDS + (_SCHEDULER_SCHEDULE_FIELDS if has_default_location else ())
    visible = {key: status[key] for key in fields if key in status}
    last_result = status.get('last_result')
    if isinstance(last_result, dict):
        summary = {key: value for key, value in last_result.items() if key not in ('calculation', 'calculations')}
        if has_default_location and 'calculation' in last_result:
            summary['calculation'] = last_result['calculation']
        calculations = last_result.get('calculations')
        if isinstance(calculations, dict):
            summary['calculations'] = {
                location_id: result for location_id, result in calculations.items() if location_id in accessible_ids
            }
        visible['last_result'] = summary
    return visible


@skytonight_bp.route('/api/skytonight/scheduler/status', methods=['GET'])
@login_required
def skytonight_scheduler_status_api():
    """Get SkyTonight scheduler status."""
    sched = get_skytonight_scheduler_for_api()
    if sched == 'remote_scheduler':
        return jsonify(_scheduler_status_for_request(get_remote_skytonight_scheduler_status()))
    if sched:
        return jsonify(_scheduler_status_for_request(sched.get_status()))
    return jsonify(
        {
            'running': False,
            'enabled': bool(load_config().get('skytonight', {}).get('enabled', False)),
            'last_run': None,
            'next_run': None,
            'is_executing': False,
            'mode': 'idle',
            'reason': 'SkyTonight scheduler not running',
            'server_time_valid': False,
            'server_time': None,
            'timezone': str(_skytonight_request_location().get('timezone') or 'UTC'),
            'last_error': None,
            'last_result': {},
            'progress': {
                'execution_duration_seconds': None,
            },
        }
    )


@skytonight_bp.route('/api/skytonight/scheduler/trigger', methods=['POST'])
@admin_required
def trigger_skytonight_scheduler_api():
    """Manually trigger SkyTonight execution."""
    sched = get_skytonight_scheduler_for_api()
    if sched == 'remote_scheduler':
        trigger_file = get_skytonight_scheduler_trigger_file()
        try:
            with open(trigger_file, 'w', encoding='utf-8') as file_obj:
                file_obj.write('trigger_now')
            return jsonify({'status': 'triggered', 'message': 'Trigger signal sent to SkyTonight scheduler worker'})
        except Exception as e:
            logger.error(f'Failed to create SkyTonight trigger file: {e}')
            return jsonify({'error': 'Failed to trigger SkyTonight scheduler'}), 500
    if sched:
        return jsonify(sched.trigger_now())
    return jsonify({'error': 'SkyTonight scheduler not running'}), 500


@skytonight_bp.route('/api/skytonight/dataset/status', methods=['GET'])
@login_required
def skytonight_dataset_status_api():
    """Return current SkyTonight dataset metadata and counts."""
    dataset = skytonight_targets.load_targets_dataset()
    targets = dataset.get('targets', []) if isinstance(dataset, dict) else []
    metadata = dataset.get('metadata', {}) if isinstance(dataset, dict) else {}
    scheduler = get_skytonight_scheduler_for_api()
    if scheduler == 'remote_scheduler':
        scheduler_status = get_remote_skytonight_scheduler_status()
    elif scheduler:
        scheduler_status = scheduler.get_status()
    else:
        scheduler_status = {'running': False, 'is_executing': False}
    scheduler_status = _scheduler_status_for_request(scheduler_status)

    deep_sky_count = 0
    for target in targets:
        category = getattr(target, 'category', None)
        if category is None and isinstance(target, dict):
            category = target.get('category')
        if str(category or '').strip() == 'deep_sky':
            deep_sky_count += 1

    return jsonify(
        {
            'enabled': bool(load_config().get('skytonight', {}).get('enabled', False)),
            'loaded': bool(dataset.get('loaded', False)),
            'dataset_file': str(dataset.get('dataset_file', '')),
            'metadata': metadata if isinstance(metadata, dict) else {},
            'computed_counts': {
                'targets_total': len(targets),
                'deep_sky': deep_sky_count,
            },
            'calculations_cached': has_calculation_results(_skytonight_request_location().get('id')),
            'scheduler': {
                'running': scheduler_status.get('running', False),
                'is_executing': scheduler_status.get('is_executing', False),
                'last_run': scheduler_status.get('last_run'),
                'next_run': scheduler_status.get('next_run'),
                'mode': scheduler_status.get('mode'),
                'reason': scheduler_status.get('reason'),
            },
        }
    )


@skytonight_bp.route('/api/skytonight/dataset/rebuild', methods=['POST'])
@admin_required
def skytonight_dataset_rebuild_api():
    """Force a SkyTonight dataset rebuild immediately."""
    try:
        result = _run_skytonight_refresh()
        return jsonify({'status': 'rebuilt', **result})
    except Exception as e:
        logger.error(f'Failed to rebuild SkyTonight dataset: {e}')
        return jsonify({'error': 'Failed to rebuild SkyTonight dataset'}), 500


@skytonight_bp.route('/api/skytonight/log', methods=['GET'])
@admin_required
def skytonight_log_api():
    """Return the latest SkyTonight calculation log content (every location's runs: administrators only)."""
    try:
        ensure_skytonight_directories()
        if not os.path.isfile(SKYTONIGHT_CALCULATION_LOG_FILE):
            return jsonify({'log_content': ''})

        with open(SKYTONIGHT_CALCULATION_LOG_FILE, encoding='utf-8') as file_obj:
            return jsonify({'log_content': file_obj.read()})
    except Exception as e:
        logger.error(f'Error getting SkyTonight log content: {e}')
        return jsonify({'error': 'Internal server error'}), 500


@skytonight_bp.route('/api/skytonight/reports', methods=['GET'])
@login_required
def get_skytonight_reports_api():
    """Return SkyTonight report payload."""
    try:
        user = get_current_user()
        user_id = user.user_id if user else None
        if not user_id or not user:  # pragma: no cover
            return jsonify({'error': 'User not authenticated'}), 401
        return jsonify(_build_skytonight_reports_payload(None, user_id, user.username))
    except Exception as e:
        logger.error(f'Error getting SkyTonight reports: {e}')
        return jsonify({'error': 'Internal server error'}), 500


@skytonight_bp.route('/api/skytonight/reports/<catalogue>', methods=['GET'])
@login_required
def get_skytonight_catalogue_reports_api(catalogue: str):
    """Return SkyTonight report payload filtered by a deep-sky catalogue alias."""
    try:
        user = get_current_user()
        user_id = user.user_id if user else None
        if not user_id or not user:  # pragma: no cover
            return jsonify({'error': 'User not authenticated'}), 401

        if not re.match(r'^[a-zA-Z0-9_-]+$', catalogue):
            logger.warning(f'Invalid catalogue name: {catalogue}')
            return jsonify({'error': 'Invalid catalogue name'}), 400

        return jsonify(_build_skytonight_reports_payload(catalogue, user_id, user.username))
    except Exception as e:
        logger.error(f'Error getting SkyTonight catalogue reports: {e}')
        return jsonify({'error': 'Internal server error'}), 500


@skytonight_bp.route('/api/skytonight/alttime/<target_id>', methods=['GET'])
@login_required
def get_skytonight_alttime_api(target_id: str):
    """Return altitude-time JSON data for a single target's graph popup.

    Accepts an optional ``?location_id=`` query param so a caller can pin the lookup
    to a specific accessible location (e.g. Plan My Night reading a plan's pinned
    location) instead of the viewer's currently active one.
    """
    if not re.match(r'^[a-zA-Z0-9_-]+$', target_id):
        return jsonify({'error': 'Invalid target identifier'}), 400

    request_location = _skytonight_request_location_override(request.args.get('location_id'))
    file_path = os.path.realpath(_alttime_json_path(target_id, request_location.get('id')))
    output_dir_abs = os.path.realpath(OUTPUT_DIR)
    # Path traversal guard. realpath + startswith (rather than
    # os.path.commonpath) is the pattern CodeQL's py/path-injection query
    # recognises as a sanitizer barrier.
    if not file_path.startswith(output_dir_abs + os.sep):
        return jsonify({'error': 'Invalid target identifier'}), 400

    data: dict[str, Any] | None = None
    if os.path.isfile(file_path):
        try:
            with open(file_path, encoding='utf-8') as fobj:
                data = json.load(fobj)
        except Exception:
            logger.exception(f'Error reading alttime JSON for target {target_id}')
            return jsonify({'error': 'Internal server error'}), 500
    elif target_id.startswith('comet-'):
        # Comets excluded from tonight's saved results (e.g. never clearing the
        # site's altitude/airmass floor) have no saved file - compute their
        # trajectory on demand instead of 404ing, so a borderline comet's curve
        # can still be inspected from the Notable Events calendar.
        try:
            data = compute_comet_alttime_on_demand(target_id, request_location)
        except Exception:
            logger.exception(f'On-demand alttime computation failed for target {target_id}')
            return jsonify({'error': 'Internal server error'}), 500
    elif target_id.startswith(transients.ID_PREFIX):
        # New supernovae and novae are not part of the nightly calculation
        try:
            target = transients.find(target_id)
            data = compute_alttime_on_demand(target, request_location) if target else None
        except Exception:
            logger.exception(f'On-demand alttime computation failed for target {target_id}')
            return jsonify({'error': 'Internal server error'}), 500

    if data is None:
        return jsonify({'error': 'Altitude-time data not available for this target'}), 404

    # Always inject the current horizon profile so the chart reflects the
    # live profile even for alttime files pre-dating it. Since v1.2 the
    # horizon lives on the location preset the calculation ran for (the
    # requester's active preset) - keeps the overlay consistent with the data.
    current_horizon = request_location.get('horizon_profile') or []
    if current_horizon:
        data['horizon_profile'] = current_horizon
    elif 'horizon_profile' not in data:
        data['horizon_profile'] = []

    # Night context drawn next to the target: the Moon's curve and the hourly sky
    # conditions. Both are read from what is already on disk / in cache; a failure only
    # drops the extra layer, never the graph itself.
    location_id = request_location.get('id')
    data['moon_altitudes'] = alttime_context.moon_altitudes_for(data, _load_moon_alttime(location_id))
    try:
        astro_entry = cache_store.load_location_cache('astro_weather', location_id)
        hourly_rows = (astro_entry.get('data') or {}).get('hourly_data') or []
    except Exception:
        logger.exception('Failed to read the astro weather cache for the altitude-time graph')
        hourly_rows = []
    data['conditions'] = alttime_context.night_conditions(data, hourly_rows)
    return jsonify(data)


def _load_moon_alttime(location_id: str | None) -> dict[str, Any] | None:
    """Return the Moon's altitude-time data written for ``location_id``, or None."""
    path = _alttime_json_path(alttime_context.MOON_TARGET_ID, location_id)
    if not os.path.isfile(path):
        return None
    try:
        with open(path, encoding='utf-8') as fobj:
            loaded = json.load(fobj)
    except Exception:
        logger.exception(f'Failed to read the Moon altitude-time file for location {location_id}')
        return None
    return loaded if isinstance(loaded, dict) else None


@skytonight_bp.route('/api/skytonight/visibility-calendar', methods=['GET'])
@login_required
def get_skytonight_visibility_calendar_api():
    """Return the 12-month visibility calendar for a fixed deep-sky target.

    Query params:
      - ``target``: catalogue id or name (required).
      - ``year``: 4-digit year; defaults to the current year at the active location,
        clamped to [current_year - 1, current_year + 5].
    """
    target = (request.args.get('target') or '').strip()
    if not target or not re.match(r'^[A-Za-z0-9 _.+\-]{1,64}$', target):
        return jsonify({'error': 'Invalid target identifier'}), 400

    location = _skytonight_request_location()
    tz_name = str(location.get('timezone') or 'UTC')
    try:
        now_local = datetime.now(ZoneInfo(tz_name))
    except Exception:
        now_local = datetime.now(UTC)
    current_year = now_local.year

    year_raw = request.args.get('year')
    try:
        year = int(year_raw) if year_raw not in (None, '') else current_year
    except TypeError, ValueError:
        year = current_year
    year = max(
        current_year + visibility_calendar.YEAR_OFFSET_MIN,
        min(current_year + visibility_calendar.YEAR_OFFSET_MAX, year),
    )

    try:
        payload = visibility_calendar.get_visibility_calendar(target, location, year)
    except Exception:
        logger.exception(f'Error building visibility calendar for {target!r}')
        return jsonify({'error': 'Internal server error'}), 500
    return jsonify(payload)


_HEATMAP_TARGET_RE = re.compile(r'^[A-Za-z0-9 _.+\-]{1,64}$')


@skytonight_bp.route('/api/skytonight/visibility-heatmap', methods=['GET'])
@login_required
def get_skytonight_visibility_heatmap_api():
    """Return the 52-week visibility heatmap of many fixed deep-sky targets.

    Query params (one of):
      - ``source=wishlist``: the caller's Wishlist (positions frozen at add time).
      - ``targets``: comma-separated catalogue ids or names, resolved against the
        SkyTonight dataset only.

    Starts on tonight's local date at the caller's active location. At most
    ``visibility_heatmap.MAX_TARGETS`` rows; ``truncated`` says when more were asked.
    """
    source = (request.args.get('source') or '').strip().lower()
    raw_targets = (request.args.get('targets') or '').strip()
    if source not in ('', 'wishlist') or (source != 'wishlist' and not raw_targets):
        return jsonify({'error': 'Give source=wishlist or a targets list'}), 400

    location = _skytonight_request_location()
    tz_name = str(location.get('timezone') or 'UTC')
    try:
        start = datetime.now(ZoneInfo(tz_name)).date()
    except Exception:
        # An unreadable zone: the whole heatmap (start, full moons, nights) is read in UTC
        tz_name = 'UTC'
        location = {**location, 'timezone': tz_name}
        start = datetime.now(UTC).date()

    try:
        if source == 'wishlist':
            user = get_current_user()
            if not user:  # pragma: no cover - login_required guarantees a user
                return jsonify({'error': 'User not authenticated'}), 401
            items = wishlist.load_user_wishlist(user.user_id, user.username).get('items', [])
            candidates = [
                {**item, 'id': item.get('target_id') or item.get('name'), 'name': item.get('name')}
                for item in items
                if item.get('ra_deg') is not None and item.get('dec_deg') is not None
            ]
            unsupported = [
                {'name': item.get('name'), 'reason': 'moving_target' if item.get('moving') else 'not_found'}
                for item in items
                if item.get('ra_deg') is None or item.get('dec_deg') is None
            ]
        else:
            identifiers = [part.strip() for part in raw_targets.split(',') if part.strip()]
            if not identifiers or any(not _HEATMAP_TARGET_RE.match(part) for part in identifiers):
                return jsonify({'error': 'Invalid target identifier'}), 400
            # Resolve a little past the cap so a few unknown names do not leave rows unused.
            candidates, unsupported = visibility_heatmap.resolve_dataset_targets(
                identifiers[: visibility_heatmap.MAX_TARGETS * 2]
            )

        weeks = visibility_heatmap.HEATMAP_WEEKS
        last_night = visibility_heatmap.sample_dates(start, weeks)[-1]
        full_moons = moon_calendar.full_moon_dates(start - timedelta(days=4), last_night + timedelta(days=4), tz_name)
        payload = visibility_heatmap.build_heatmap(candidates, location, start, full_moons, weeks)
    except Exception:
        logger.exception('Error building the visibility heatmap')
        return jsonify({'error': 'Internal server error'}), 500

    return jsonify(
        {
            **payload,
            'start': start.isoformat(),
            'unsupported': unsupported,
            'truncated': len(candidates) > visibility_heatmap.MAX_TARGETS,
            'max_targets': visibility_heatmap.MAX_TARGETS,
            'location_name': location.get('name'),
        }
    )


@skytonight_bp.route('/api/skytonight/framing', methods=['GET'])
@login_required
def get_skytonight_framing_api():
    """Return what the framing simulator needs for one fixed deep-sky target.

    Query params:
      - ``target``: catalogue id or name (required).

    The payload carries the resolved target (coordinates, apparent size), the allowed
    background image fields of view, one frame per enabled and valid equipment
    combination (own or shared) that has a camera sensor and a focal length, the other
    combinations with what they lack (``unframeable``), and the combination to select by
    default (the best fit).
    """
    target = (request.args.get('target') or '').strip()
    if not target or not re.match(r'^[A-Za-z0-9 _.+\-]{1,64}$', target):
        return jsonify({'error': 'Invalid target identifier'}), 400

    try:
        user = get_current_user()
        user_id = user.user_id if user else None
        if not user_id:  # pragma: no cover
            return jsonify({'error': 'User not authenticated'}), 401

        resolved = sky_framing.resolve_target(target)
        if not resolved.get('supported'):
            return jsonify({'supported': False, 'reason': resolved.get('reason'), 'target': {'name': resolved['name']}})

        combinations = _active_combinations_for_user(user_id)
        telescopes_by_id, cameras_by_id = equipment_profiles.index_telescopes_and_cameras(user_id)
        frames = equipment_framing.build_frames(
            combinations, telescopes_by_id, cameras_by_id, resolved.get('size_arcmin')
        )
        return jsonify(
            {
                'supported': True,
                'target': {
                    'target_id': resolved['target_id'],
                    'name': resolved['name'],
                    'object_type': resolved['object_type'],
                    'ra_deg': resolved['ra_deg'],
                    'dec_deg': resolved['dec_deg'],
                    'size_arcmin': resolved['size_arcmin'],
                    'size_minor_arcmin': resolved.get('size_minor_arcmin'),
                    'position_angle_deg': resolved.get('position_angle_deg'),
                },
                'image': {
                    'key': resolved['image_key'],
                    'size_px': sky_framing.IMAGE_SIZE_PX,
                    'fovs_deg': list(sky_framing.FOV_LADDER_DEG),
                    'credit': object_info.DSS2_IMAGE_CREDIT,
                },
                'has_combinations': bool(combinations),
                'frames': frames,
                'unframeable': equipment_framing.list_unframeable(combinations, telescopes_by_id, cameras_by_id),
                'default_combination_id': equipment_framing.pick_default_frame(frames),
            }
        )
    except Exception:
        logger.exception(f'Error building framing data for {target!r}')
        return jsonify({'error': 'Internal server error'}), 500


@skytonight_bp.route('/api/skytonight/framing/image/<filename>', methods=['GET'])
@login_required
def get_skytonight_framing_image_api(filename: str):
    """Serve a locally cached DSS2 background image, e.g. "10.684708_41.268750_4.00.jpg".

    The filename encodes right ascension, declination and field of view (degrees); the
    field of view must be one of sky_framing.FOV_LADDER_DEG. Downloaded from CDS hips2fits
    (or rendered from a DSS2 HiPS mirror when CDS is down) on first request, then served
    from data/cache/framing_images/.
    """
    parsed = sky_framing.parse_image_filename(filename)
    if parsed is None:
        return jsonify({'error': 'invalid_filename'}), 400
    ra_deg, dec_deg, fov_deg = parsed

    if sky_framing.ensure_cached_image(ra_deg, dec_deg, fov_deg) is None:
        return jsonify({'error': 'image_unavailable'}), 502

    canonical = sky_framing.image_filename(ra_deg, dec_deg, fov_deg)
    return send_from_directory(sky_framing.FRAMING_IMAGE_CACHE_DIR, canonical, max_age=2592000)


@skytonight_bp.route('/api/skytonight/combination-recommendations', methods=['POST'])
@login_required
def get_skytonight_combination_recommendations_api():
    """Return per-user equipment-combination recommendations (1-5 rating) for one target.

    This endpoint is user-specific and on-demand, independent from the
    scheduler-based SkyTonight calculations. Only enabled and valid combinations
    (own or shared) are considered - see equipment_profiles.compute_combination_validity_status.
    """
    try:
        user = get_current_user()
        user_id = user.user_id if user else None
        if not user_id:  # pragma: no cover
            return jsonify({'error': 'User not authenticated'}), 401

        target_payload = request.get_json(silent=True) or {}
        if not isinstance(target_payload, dict):
            return jsonify({'error': 'Invalid payload'}), 400

        active_combinations = _active_combinations_for_user(user_id)

        if not active_combinations:
            return jsonify(
                {
                    'has_combinations': False,
                    'target': target_payload,
                    'recommendations': [],
                }
            )

        mag_value = target_payload.get('mag')
        if mag_value is None:
            mag_value = target_payload.get('visual magnitude')

        normalized_target = {
            'id': target_payload.get('id', ''),
            'target_name': target_payload.get('target_name') or target_payload.get('target name') or '',
            'type': target_payload.get('type') or target_payload.get('object_type') or '',
            'size': target_payload.get('size'),
            'mag': mag_value,
        }
        telescopes_by_id, cameras_by_id = equipment_profiles.index_telescopes_and_cameras(user_id)
        recommendations = _recommend_combinations_for_target(
            normalized_target, active_combinations, telescopes_by_id, cameras_by_id
        )

        return jsonify(
            {
                'has_combinations': bool(active_combinations),
                'target': normalized_target,
                'recommendations': recommendations,
            }
        )
    except Exception:
        logger.exception('Error computing combination recommendations')
        return jsonify({'error': 'Internal server error'}), 500


@skytonight_bp.route('/api/skytonight/skymap', methods=['GET'])
@login_required
def get_skytonight_skymap_api():
    """Return sky map trajectory data (az/alt arrays per visible target)."""
    request_location = _skytonight_request_location()
    skymap_file = get_skymap_file(request_location.get('id'))
    if not os.path.isfile(skymap_file):
        return jsonify({'targets': []}), 200
    try:
        with open(skymap_file, encoding='utf-8') as fobj:
            data = json.load(fobj)
        targets = data.get('targets', [])

        # Translate 3-letter constellation abbreviations to full names
        for tgt in targets:
            abbr = tgt.get('constellation', '')
            if abbr:
                tgt['constellation'] = full_constellation_name(abbr)

        # Backfill the messier flag for skymap files written before this field was added.
        # Cross-reference against dso_results.json (already loaded; O(n) pass).
        needs_enrichment = any(tgt.get('category') == 'deep_sky' and 'messier' not in tgt for tgt in targets)
        dso_results_file = get_dso_results_file(request_location.get('id'))
        if needs_enrichment and os.path.isfile(dso_results_file):
            dso_data = load_json_file(dso_results_file, default={})
            messier_ids = {
                item.get('target_id', ''): bool('Messier' in (item.get('catalogue_names') or {}))
                for item in dso_data.get('deep_sky', [])
            }
            for tgt in targets:
                if tgt.get('category') == 'deep_sky' and 'messier' not in tgt:
                    tgt['messier'] = messier_ids.get(tgt.get('id', ''), False)

        # Include constraints so the frontend can draw horizon lines on the map.
        # horizon_profile comes from the active location's preset (v1.2).
        cfg = load_config()
        constraints = cfg.get('skytonight', {}).get('constraints', {})
        return jsonify(
            {
                'targets': targets,
                # Times of the 'alt' / 'az' samples; missing from files written before they were recorded
                'times_utc': data.get('times_utc') or [],
                'timezone': request_location.get('timezone') or 'UTC',
                'constraints': {
                    'altitude_constraint_min': float(constraints.get('altitude_constraint_min', 30)),
                    'horizon_profile': request_location.get('horizon_profile') or [],
                },
            }
        )
    except Exception:
        logger.exception('Error reading skymap data file')
        return jsonify({'error': 'Internal server error'}), 500


@skytonight_bp.route('/api/skytonight/data/bodies', methods=['GET'])
@login_required
def get_skytonight_data_bodies_api():
    """Return only Solar system body results (reactive per-section endpoint)."""
    try:
        user = get_current_user()
        if not user:  # pragma: no cover
            return jsonify({'error': 'User not authenticated'}), 401
        return jsonify(_build_bodies_section_payload(user.user_id, user.username))
    except Exception:
        logger.exception('Error building bodies section payload')
        return jsonify({'error': 'Internal server error'}), 500


@skytonight_bp.route('/api/skytonight/data/comets', methods=['GET'])
@login_required
def get_skytonight_data_comets_api():
    """Return only comet results (reactive per-section endpoint)."""
    try:
        user = get_current_user()
        if not user:  # pragma: no cover
            return jsonify({'error': 'User not authenticated'}), 401
        return jsonify(_build_comets_section_payload(user.user_id, user.username))
    except Exception:
        logger.exception('Error building comets section payload')
        return jsonify({'error': 'Internal server error'}), 500


def _build_transients_payload(user_id: str, username: str) -> dict[str, Any]:
    """The new supernovae and novae with their visibility tonight from the active location."""
    location = _skytonight_request_location()
    found = transients_tonight.tonight(location)
    plan_state = plan_my_night.get_plan_with_timeline(user_id, username).get('state', 'none')
    preloaded: dict[str, Any] = {
        '_preloaded_astrodex': astrodex.load_user_astrodex(user_id),
        '_preloaded_plan_entries': _preload_all_current_plan_entries(user_id, username),
        '_preloaded_wishlist': _preload_wishlist_index(user_id, username),
    }
    rows = []
    for item in found['objects']:
        target = transients.as_target(item)
        # Rows are changed below: never the shared list
        row = {**item, 'object_type': target.object_type, 'catalogue': transients.CATALOGUE}
        row.update(ra_hms=hours_to_hms(item['ra_hours']), dec_dms=degrees_to_dms(item['dec_degrees']))
        _annotate_skytonight_item(row, user_id, username, transients.CATALOGUE, plan_state, **preloaded)
        rows.append(row)
    return {
        **found,
        'objects': rows,
        'timezone': location.get('timezone') or 'UTC',
        'source_url': tns_client.OBJECT_PAGE_URL,
    }


@skytonight_bp.route('/api/skytonight/data/transients', methods=['GET'])
@login_required
def get_skytonight_data_transients_api():
    """New supernovae, novae and other transients of the last weeks, with their visibility tonight.

    ``state`` is ``off`` until the administrator gives the name the source asks for, ``pending`` until
    the first list is read, then ``ready``.
    """
    try:
        user = get_current_user()
        if not user:  # pragma: no cover
            return jsonify({'error': 'User not authenticated'}), 401
        return jsonify(_build_transients_payload(user.user_id, user.username))
    except Exception:
        logger.exception('Error building transients payload')
        return jsonify({'error': 'Internal server error'}), 500


@skytonight_bp.route('/api/skytonight/transients/highlights', methods=['GET'])
@login_required
def get_transient_highlights_api():
    """The bright or nearby supernovae and novae of the last weeks that are observable tonight (at most three)."""
    try:
        location = _skytonight_request_location()
        return jsonify(
            {
                'enabled': transients.is_enabled(),
                'timezone': location.get('timezone') or 'UTC',
                'objects': transients_tonight.highlights(location),
            }
        )
    except Exception:
        logger.exception('Error building transient highlights')
        return jsonify({'error': 'Internal server error'}), 500


@skytonight_bp.route('/api/skytonight/data/dso', methods=['GET'])
@login_required
def get_skytonight_data_dso_api():
    """Return only deep-sky object results (reactive per-section endpoint).

    Optional query params:
      - ``catalogue``: filter to a single catalogue.
      - v1.4 advanced filters, all applied server-side before the result-set cut:
        ``size_min``, ``size_max``, ``sb_max``, ``alt_window_min_deg``,
        ``alt_window_start``, ``alt_window_end``, ``combination_id``, ``fov_fit``,
        ``max_integration_h``, and (v1.10) ``moon_suited`` for the targets that suit
        tonight's Moon. Malformed values are ignored rather than rejected.
    """
    try:
        user = get_current_user()
        if not user:  # pragma: no cover
            return jsonify({'error': 'User not authenticated'}), 401
        catalogue = request.args.get('catalogue', '').strip() or None
        if catalogue and not re.match(r'^[a-zA-Z0-9_-]+$', catalogue):
            return jsonify({'error': 'Invalid catalogue name'}), 400
        combination_id = (request.args.get('combination_id') or '').strip()
        if combination_id and not re.match(r'^[A-Za-z0-9_-]{1,64}$', combination_id):
            return jsonify({'error': 'Invalid combination id'}), 400
        cfg = load_config()
        constraints = cfg.get('skytonight', {}).get('constraints', {}) if isinstance(cfg, dict) else {}
        filters = _parse_dso_advanced_filters(request.args, constraints)
        return jsonify(_build_dso_section_payload(catalogue, user.user_id, user.username, filters=filters))
    except Exception:
        logger.exception('Error building DSO section payload')
        return jsonify({'error': 'Internal server error'}), 500


@skytonight_bp.route('/api/skytonight/moon-advice', methods=['GET'])
@login_required
def get_skytonight_moon_advice_api():
    """Tonight's Moon-aware filter advice for the active location (v1.10).

    Optional query param ``combination_id`` (own or shared) adds what that equipment's
    filters and camera change to the advice. The sentence is built by the browser from the
    returned level and figures (i18n), never sent as text.
    """
    try:
        user = get_current_user()
        if not user:  # pragma: no cover
            return jsonify({'error': 'User not authenticated'}), 401
        combination_id = (request.args.get('combination_id') or '').strip() or None
        if combination_id and not re.match(r'^[A-Za-z0-9_-]{1,64}$', combination_id):
            return jsonify({'error': 'Invalid combination id'}), 400
        return jsonify(_build_moon_advice(user.user_id, combination_id))
    except Exception:
        logger.exception('Error building the Moon advice')
        return jsonify({'error': 'Internal server error'}), 500


# Difficulty tiers a given experience_level preference is allowed to see.
_EXPERIENCE_LEVEL_ALLOWED_DIFFICULTIES: dict[str, set[Any]] = {
    'beginner': {'beginner'},
    'intermediate': {'beginner', 'intermediate'},
    'advanced': {'beginner', 'intermediate', 'advanced'},
}


def _experience_level_allowed_difficulties(experience_level: str) -> set[Any]:
    """Return the difficulty tiers a given experience_level preference is allowed to see."""
    return _EXPERIENCE_LEVEL_ALLOWED_DIFFICULTIES.get(
        experience_level, _EXPERIENCE_LEVEL_ALLOWED_DIFFICULTIES['advanced']
    )


def _filter_targets_by_experience_level(targets: list[dict[str, Any]], experience_level: str) -> list[dict[str, Any]]:
    """Return only the targets whose `difficulty` tier is allowed for experience_level."""
    allowed = _experience_level_allowed_difficulties(experience_level)
    return [item for item in targets if item.get('difficulty', 'intermediate') in allowed]


# Fallback estimated integration time (hours) by difficulty tier, used when a
# recommended target has no matching entry in the curated beginner catalog.
_DIFFICULTY_ESTIMATED_HOURS: dict[str, float] = {
    'beginner': 2.0,
    'intermediate': 4.0,
    'advanced': 8.0,
}

_RECOMMENDATIONS_DEFAULT_LIMIT = 5
_RECOMMENDATIONS_MAX_LIMIT = 10


def _build_beginner_catalog_hours_lookup() -> dict[str, float]:
    """Return a normalized-catalogue-id -> typical_integration_hours lookup from the beginner catalog."""
    lookup: dict[str, float] = {}
    for entry in beginner_catalog.load_beginner_catalog():
        key = _normalize_catalogue_key(entry.get('catalogue_id'))
        hours = entry.get('typical_integration_hours')
        if key and hours is not None:
            lookup[key] = hours
    return lookup


@skytonight_bp.route('/api/skytonight/recommendations', methods=['GET'])
@login_required
def get_skytonight_recommendations_api():
    """Return a small, difficulty-filtered set of "what to shoot tonight" target recommendations.

    Filters ``dso_results.json`` by the user's ``experience_level`` preference, sorts the
    remaining targets by AstroScore descending, and returns the top N (default 5, max 10).
    """
    try:
        user = get_current_user()
        if not user:  # pragma: no cover
            return jsonify({'error': 'User not authenticated'}), 401

        try:
            limit = int(request.args.get('limit', _RECOMMENDATIONS_DEFAULT_LIMIT))
        except TypeError, ValueError:
            limit = _RECOMMENDATIONS_DEFAULT_LIMIT
        limit = max(1, min(limit, _RECOMMENDATIONS_MAX_LIMIT))

        preferences = user_manager.get_user_preferences(user.user_id)
        experience_level = preferences.get('experience_level', 'advanced')

        # Shared, read-only copy: candidates is a new list and targets are new dicts.
        dso_data = load_shared_json(get_dso_results_file(_skytonight_request_location().get('id')), default={})
        deep_sky = dso_data.get('deep_sky', []) if isinstance(dso_data, dict) else []

        candidates = _filter_targets_by_experience_level(deep_sky, experience_level)
        candidates.sort(key=lambda item: item.get('astro_score') or 0.0, reverse=True)
        candidates = candidates[:limit]

        hours_lookup = _build_beginner_catalog_hours_lookup()
        preloaded_plan_entries = _preload_all_current_plan_entries(user.user_id, user.username)
        preloaded_astrodex = astrodex.load_user_astrodex(user.user_id, user.username)

        targets = []
        for item in candidates:
            catalogue_names: dict[str, str] = item.get('catalogue_names', {}) or {}
            preferred_name = str(item.get('preferred_name', '') or '').strip()
            difficulty = item.get('difficulty', 'intermediate')
            source_catalogue = _resolve_source_catalogue(catalogue_names, preferred_name)
            canonical_id = (
                str(catalogue_names.get('OpenNGC') or catalogue_names.get('OpenIC') or '').strip() or preferred_name
            )
            messier = str(catalogue_names.get('Messier') or '').strip() or None

            matched_hours = None
            for name in catalogue_names.values():
                matched_hours = hours_lookup.get(_normalize_catalogue_key(name))
                if matched_hours is not None:
                    break
            if matched_hours is not None:
                estimated_hours = matched_hours
                is_estimate = False
            else:
                estimated_hours = _DIFFICULTY_ESTIMATED_HOURS.get(difficulty, 4.0)
                is_estimate = True

            in_astrodex = (
                astrodex.is_item_in_preloaded_astrodex(preloaded_astrodex, preferred_name, source_catalogue)
                if preferred_name
                else False
            )
            in_plan = (
                plan_my_night.is_target_in_entries(preloaded_plan_entries, source_catalogue, preferred_name)
                if preferred_name
                else False
            )

            coordinates = item.get('coordinates') or {}
            thumbnail_url = None
            ra_hours = coordinates.get('ra_hours')
            dec_degrees = coordinates.get('dec_degrees')
            if ra_hours is not None and dec_degrees is not None:
                thumbnail_url = object_info.get_object_image_proxy_url(ra_hours * 15.0, dec_degrees)

            targets.append(
                {
                    'target_id': item.get('target_id', ''),
                    'id': canonical_id,
                    'messier': messier,
                    'preferred_name': preferred_name,
                    'catalogue': source_catalogue,
                    'object_type': item.get('object_type', ''),
                    'constellation': item.get('constellation', ''),
                    'coordinates': item.get('coordinates'),
                    'difficulty': difficulty,
                    'difficulty_score': item.get('difficulty_score', 0),
                    'astro_score': item.get('astro_score'),
                    'magnitude': item.get('magnitude'),
                    'size_arcmin': item.get('size_arcmin'),
                    'estimated_integration_hours': estimated_hours,
                    'estimated_integration_hours_is_estimate': is_estimate,
                    'thumbnail_url': thumbnail_url,
                    'in_astrodex': in_astrodex,
                    'in_plan': in_plan,
                }
            )

        return jsonify(
            {
                'targets': targets,
                'experience_level': experience_level,
                'count': len(targets),
            }
        )
    except Exception:
        logger.exception('Error building SkyTonight recommendations payload')
        return jsonify({'error': 'Internal server error'}), 500


@skytonight_bp.route('/api/skytonight/logs/<catalogue>', methods=['GET'])
@admin_required
def get_catalogue_log(catalogue: str):
    """Legacy-compatible log endpoint returning SkyTonight calculation log (administrators only)."""
    if not re.match(r'^[a-zA-Z0-9_-]+$', catalogue):
        logger.warning(f"Invalid catalogue name: {catalogue}")
        return jsonify({"error": "Invalid catalogue name"}), 400

    try:
        ensure_skytonight_directories()
        log_file = SKYTONIGHT_CALCULATION_LOG_FILE

        if not os.path.exists(log_file):
            return jsonify({"error": "Log file not found"}), 404

        if os.path.getsize(log_file) == 0:
            return jsonify({"error": "Log file is empty"}), 404

        with open(log_file, encoding='utf-8') as f:
            log_content = f.read()

        return jsonify(
            {
                "catalogue": "skytonight",
                "log_content": log_content,
                "file_size": os.path.getsize(log_file),
            }
        )

    except Exception as e:
        logger.error(f"Error getting catalogue log: {e}")
        return jsonify({'error': 'Internal server error'}), 500


@skytonight_bp.route('/api/skytonight/logs/<catalogue>/exists', methods=['GET'])
@login_required
def check_catalogue_log_exists(catalogue: str):
    """Legacy-compatible log existence endpoint for SkyTonight log."""
    if not re.match(r'^[a-zA-Z0-9_-]+$', catalogue):
        logger.warning(f"Invalid catalogue name: {catalogue}")
        return jsonify({"error": "Invalid catalogue name"}), 400

    try:
        ensure_skytonight_directories()
        log_file = SKYTONIGHT_CALCULATION_LOG_FILE
        log_exists = os.path.exists(log_file) and os.path.getsize(log_file) > 0
        return jsonify(
            {
                "catalogue": "skytonight",
                "log_exists": log_exists,
            }
        )

    except Exception:
        logger.exception("Error checking if catalogue log exists")
        return jsonify({'error': 'Internal server error'}), 500


@skytonight_bp.route('/api/skytonight/target-debug', methods=['GET'])
@login_required
def skytonight_target_debug():
    """Return per-constraint diagnostic data for a target searched by name.

    Computes the same observability checks as the nightly scheduler and
    explains why the target would or would not appear in SkyTonight results.

    Query parameters
    ----------------
    name : str
        Target name (e.g. 'M 31', 'NGC 224', 'Jupiter').
    """
    name = (request.args.get('name') or '').strip()
    if not name:
        return jsonify({'error': 'Missing name parameter'}), 400

    try:
        config = load_config()
        result = compute_target_debug(name, config=config, location=_skytonight_request_location())
        return jsonify(result)
    except Exception as e:
        logger.error(f'Error in skytonight_target_debug for name={name!r}: {e}')
        return jsonify({'error': 'Internal server error'}), 500
