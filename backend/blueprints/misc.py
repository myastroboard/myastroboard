"""Miscellaneous utility routes Blueprint.

Routes: /api/skyquality, /api/convert-coordinates, /api/timezones,
/api/health, /health, /api/cache, /api/version, /api/version/check-updates,
/api/map-tiles/raster|vector|fonts/...
"""

import re
from datetime import UTC, datetime
from typing import Any
from zoneinfo import ZoneInfo, available_timezones

from flask import Blueprint, Response, jsonify, request, session

from cache import cache_store
from utils import map_tiles
from utils.auth import get_current_user, login_required
from utils.logging_config import get_logger
from utils.repo_config import (
    get_install_default_location,
    get_locations_for_user,
    get_scheduler_locations,
    load_config,
)
from utils.route_helpers import _resolve_active_location
from utils.txtconf_loader import get_repo_version
from utils.version_checker import check_for_updates

logger = get_logger(__name__)

misc_bp = Blueprint('misc', __name__)

# Coordinate conversion regex pattern (module-level constant)
# Matches DMS format: 48d38m36.16s or 48°38'36.16"
# The sign is captured separately from the degrees: reading it back from the parsed number
# loses it whenever the degrees field is a negative zero, and "-0d30m00s" (half an arcminute
# west of Greenwich) is a perfectly ordinary longitude.
DMS_PATTERN = re.compile(
    r"^(?P<sign>[+-])?(?P<degrees>\d{1,3})[d°]\s*(?P<minutes>\d{1,2})[m']\s*"
    r"(?P<seconds>\d{1,2}(?:\.\d{1,6})?)[s\"]?$"
)


@misc_bp.route('/api/skyquality', methods=['GET'])
@login_required
def get_sky_quality_api():
    """
    Return the configured sky quality (Bortle / SQM) for the current location.

    When neither bortle nor sqm is configured, sqm_source is "not_configured"
    and all numeric fields are null - the LP integration is inactive.
    """
    from weather.sky_quality import (
        BORTLE_DESCRIPTIONS,
        bortle_to_sqm,
        light_pollution_factor,
        sqm_to_bortle,
    )

    location = _resolve_active_location()
    raw_sqm = location.get('sqm')
    raw_bortle = location.get('bortle')

    sqm: float | None = None
    bortle: int | None = None
    sqm_source: str = "not_configured"

    if raw_sqm is not None and raw_bortle is not None:
        # Both provided (e.g. read from lightpollutionmap.info): trust as-is.
        # Do not re-derive bortle from sqm - the two values come from the same
        # source and may use different boundary tables.
        try:
            sqm = float(raw_sqm)
            bortle = int(raw_bortle)
            sqm_source = "user_measured"
        except TypeError, ValueError:
            pass  # malformed config value, leave sqm/bortle as None, endpoint returns 404
    elif raw_sqm is not None:
        try:
            sqm = float(raw_sqm)
            bortle = sqm_to_bortle(sqm)
            sqm_source = "user_measured"
        except TypeError, ValueError:
            pass  # malformed config value, leave sqm/bortle as None
    elif raw_bortle is not None:
        try:
            bortle = int(raw_bortle)
            sqm = bortle_to_sqm(bortle)
            sqm_source = "bortle_midpoint"
        except TypeError, ValueError:
            pass  # malformed config value, leave sqm/bortle as None

    if sqm is not None and bortle is not None:
        return jsonify(
            {
                "bortle": bortle,
                "sqm": round(sqm, 2),
                "sqm_source": sqm_source,
                "light_pollution_factor": light_pollution_factor(sqm),
                "description": BORTLE_DESCRIPTIONS.get(bortle, ""),
            }
        )

    return jsonify(
        {
            "bortle": None,
            "sqm": None,
            "sqm_source": "not_configured",
            "light_pollution_factor": None,
            "description": None,
        }
    )


@misc_bp.route('/api/convert-coordinates', methods=['POST'])
@login_required
def convert_coordinates_api():
    """Convert DMS coordinates to decimal"""
    try:
        data = request.json
        dms_str = data.get('dms', '')

        if not isinstance(dms_str, str) or len(dms_str) > 50:
            logger.warning("Coordinate conversion refused: the value is not a text of 50 characters at most")
            return jsonify({"status": "error", "message": "Invalid input"}), 400

        # Use module-level DMS_PATTERN constant
        match = DMS_PATTERN.match(dms_str.strip())

        if match:
            degrees = int(match.group('degrees'))
            minutes = int(match.group('minutes'))
            seconds = float(match.group('seconds'))

            # Convert to decimal, taking the sign from the string rather than from the
            # parsed degrees - see DMS_PATTERN above.
            decimal = degrees + minutes / 60 + seconds / 3600
            if match.group('sign') == '-':
                decimal = -decimal

            # Validate reasonable ranges (lat: -90 to 90, lon: -180 to 180)
            # Note: We don't know if this is lat or lon, so we use wider range
            if decimal < -180 or decimal > 180:
                return jsonify({"status": "error", "message": "Coordinate value out of valid range (-180 to 180)"}), 400

            return jsonify({"status": "success", "decimal": round(decimal, 6), "dms": dms_str})
        else:
            return jsonify({"status": "error", "message": "Invalid DMS format. Use format like: 48d38m36.16s"}), 400

    except Exception as e:
        logger.error(f"Error converting coordinates: {e}")
        return jsonify({'error': 'Internal server error'}), 500


@misc_bp.route('/api/timezones', methods=['GET'])
@login_required
def get_timezones_api():
    now = datetime.now(UTC)
    result = []

    for tz in sorted(available_timezones()):
        if not (tz.startswith("posix/") or tz.startswith("right/") or tz == "localtime"):
            local_time = now.astimezone(ZoneInfo(tz))
            offset = local_time.strftime('%z')

            result.append({"name": tz, "offset": offset})

    return jsonify(result)


@misc_bp.route('/api/health', methods=['GET'])
def health_api():
    """Health check endpoint"""
    return jsonify({"status": "healthy", "timestamp": datetime.now(UTC).isoformat()})


@misc_bp.route('/health', methods=['GET'])
def health_simple_api():
    """Simple health check endpoint for Docker healthcheck"""
    return jsonify({"status": "healthy", "timestamp": datetime.now(UTC).isoformat()})


def _cache_status_for_locations(status: dict[str, Any], location_ids: set[str]) -> dict[str, Any]:
    """The cache status without what it says about the presets outside *location_ids*."""
    visible = dict(status)
    visible["locations"] = {
        location_id: caches
        for location_id, caches in (status.get("locations") or {}).items()
        if location_id in location_ids
    }
    visible["execution_metrics"] = {
        label: metric
        for label, metric in (status.get("execution_metrics") or {}).items()
        if metric.get("location_id") is None or metric["location_id"] in location_ids
    }
    job, separator, location_id = str(status.get("step_name") or "").partition("@")
    if separator and location_id not in location_ids:
        visible["step_name"] = job
    return visible


@misc_bp.route('/api/cache', methods=['GET'])
@login_required
def cache_health_api():
    """
    Cache status endpoint - purely informational.
    Returns whether caches are currently valid based on TTL.
    All cache management is server-side only.

    The per-location detail covers the presets the caller can use (all of them for an
    administrator): the others are neither named nor counted.
    """
    config = load_config()
    accessible_ids = {loc["id"] for loc in get_locations_for_user(config, get_current_user())}
    status = _cache_status_for_locations(cache_store.get_cache_init_status(), accessible_ids)

    # Location id -> display name, so the update banner and the Metrics UI can label
    # per-location jobs without a second, admin-only /api/locations call.
    location_names = {
        loc["id"]: loc.get("name") or loc["id"]
        for loc in get_scheduler_locations(config)
        if loc.get("id") in accessible_ids
    }
    install_default_id = get_install_default_location(config).get("id")
    if install_default_id not in accessible_ids:
        install_default_id = None

    return jsonify(
        {
            "cache_status": status["all_ready"],
            "in_progress": status["in_progress"],
            "current_step": status.get("current_step", 0),
            "total_steps": status.get("total_steps", 0),
            "step_name": status.get("step_name", ""),
            "progress_percent": status.get("progress_percent", 0),
            "details": status,
            "location_names": location_names,
            "install_default_location_id": install_default_id,
        }
    )


@misc_bp.route('/api/version', methods=['GET'])
@login_required
def get_version_api():
    """Get application version"""
    version = get_repo_version()
    version = version.strip()
    return jsonify({"version": version})


@misc_bp.route('/api/version/check-updates', methods=['GET'])
@login_required
def check_updates_api():
    """
    Check for available updates from GitHub.
    Uses server-side caching to respect GitHub API rate limits.
    Cache TTL: 4 hours
    """
    try:
        update_info = check_for_updates()
        return jsonify(update_info)
    except Exception:
        logger.error("Error in check updates API")
        return (
            jsonify(
                {
                    "current_version": get_repo_version().strip(),
                    "update_available": False,
                    "error": "Internal server error",
                }
            ),
            500,
        )


def _serve_map_resource(
    kind: map_tiles.MapResourceKind, url_params: dict[str, Any], path_parts: tuple[Any, ...], content_type: str
):
    """Serve one map resource through the server's cache (see utils/map_tiles.py)."""
    try:
        content = map_tiles.get_resource(kind, url_params, path_parts, user_key=session.get('username', ''))
    except map_tiles.TileBudgetExceeded as exc:
        response = jsonify({"error": "Too many map tiles requested"})
        response.headers['Retry-After'] = str(exc.retry_after)
        return response, 429
    except map_tiles.TileUnavailable:
        return jsonify({"error": "Map tile unavailable"}), 502
    response = Response(content, mimetype=content_type)
    if kind.gzip:
        response.headers['Content-Encoding'] = 'gzip'
    response.headers['Cache-Control'] = f'private, max-age={kind.browser_max_age}'
    return response


@misc_bp.route('/api/map-tiles/raster/<int:z>/<int:x>/<int:y>.png', methods=['GET'])
@login_required
def get_map_raster_tile_api(z: int, x: int, y: int):
    """OpenStreetMap PNG tile: the basemap of browsers without WebGL."""
    if not map_tiles.is_valid_tile(z, x, y, map_tiles.RASTER_MAX_ZOOM):
        return jsonify({"error": "Invalid tile"}), 404
    return _serve_map_resource(map_tiles.RASTER, {'z': z, 'x': x, 'y': y}, (z, x, f'{y}.png'), 'image/png')


@misc_bp.route('/api/map-tiles/vector/<int:z>/<int:x>/<int:y>.mvt', methods=['GET'])
@login_required
def get_map_vector_tile_api(z: int, x: int, y: int):
    """OpenStreetMap Shortbread vector tile, drawn in the browser with static/map-styles/."""
    if not map_tiles.is_valid_tile(z, x, y, map_tiles.VECTOR_MAX_ZOOM):
        return jsonify({"error": "Invalid tile"}), 404
    return _serve_map_resource(
        map_tiles.VECTOR, {'z': z, 'x': x, 'y': y}, (z, x, f'{y}.mvt'), 'application/vnd.mapbox-vector-tile'
    )


@misc_bp.route('/api/map-tiles/fonts/<fontstack>/<glyph_range>.pbf', methods=['GET'])
@login_required
def get_map_glyphs_api(fontstack: str, glyph_range: str):
    """Label glyphs of the vector map styles (one 256-character block of one font)."""
    if fontstack not in map_tiles.FONT_STACKS or not map_tiles.is_valid_glyph_range(glyph_range):
        return jsonify({"error": "Invalid glyph range"}), 404
    return _serve_map_resource(
        map_tiles.FONTS,
        {'fontstack': fontstack, 'glyph_range': glyph_range},
        (fontstack, f'{glyph_range}.pbf'),
        'application/x-protobuf',
    )
