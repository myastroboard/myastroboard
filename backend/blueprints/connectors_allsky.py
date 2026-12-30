"""AllSky connector Blueprint. Routes: /api/connectors/allsky/*

Backed by connectors/allsky_connector.py. The registry listing itself is in
blueprints/connectors.py.
"""

import re
import time

import requests
from flask import Blueprint, Response, abort, jsonify, request, stream_with_context

from cache import cache_store
from connectors.allsky_connector import AllSkyConnector, fetch_from_camera
from utils import outbound
from utils.auth import admin_required, login_required
from utils.logging_config import get_logger
from utils.mqtt_connections import connection_for
from utils.repo_config import load_config

logger = get_logger(__name__)

connectors_allsky_bp = Blueprint('connectors_allsky', __name__)

# Bound once, so the route's caching does not depend on the AllSkyConnector object itself
# (which tests replace to stub out the network). The value's home stays the connector class.
_HEALTH_CACHE_TTL = AllSkyConnector.HEALTH_CACHE_TTL

# AllSky image/video files are named after the session date (YYYYMMDD). date_str is
# interpolated directly into the upstream URL path (see AllSkyConnector._keogram_url and
# friends) which the backend then fetches server-side - an unvalidated value would let a
# caller inject path segments (e.g. "..") into a request made on the server's behalf.
_ALLSKY_DATE_PATTERN = re.compile(r'^\d{8}$')

# What the proxy hands over for each module. The first type is AllSky's own, declared when its web
# server names none.
_IMAGE_TYPES = ('image/jpeg', 'image/png', 'image/webp', 'image/gif')
_VIDEO_TYPES = ('video/mp4', 'video/webm')
_MODULE_TYPES = {
    'live_image': _IMAGE_TYPES,
    'keogram': _IMAGE_TYPES,
    'startrails': _IMAGE_TYPES,
    'daily_timelapse': _VIDEO_TYPES,
}
_UNNAMED_TYPES = frozenset({'', 'application/octet-stream', 'binary/octet-stream'})
_OTHER_NAMES = {'image/jpg': 'image/jpeg', 'application/mp4': 'video/mp4'}
# The other headers handed over, and what each may hold
_RELAYED_HEADERS = {
    'Content-Length': re.compile(r'\d+'),
    'Content-Range': re.compile(r'bytes [\d*/-]+'),
    'Accept-Ranges': re.compile(r'bytes|none'),
}
# The largest file handed over, and the time the camera has to send each 64 KB of it. A paused video
# is not concerned: the browser is then the one that waits.
_MAX_BYTES = {'image': 100 * 1024 * 1024, 'video': 2 * 1024 * 1024 * 1024}
_PIECE_SECONDS = 30


@connectors_allsky_bp.route('/api/connectors/allsky/status', methods=['GET'])
@login_required
def allsky_status_api():
    """Return the AllSky sensor data of the last MQTT message (Publish Data module).

    Read straight from the file the MQTT subscriber writes (connectors/mqtt_subscriber.py), so
    any worker answers with the latest message; ``{}`` while none arrived yet or the last one is
    too old. ``_received_at`` is when the board received it.
    """
    config = load_config()
    allsky_cfg = config.get("connectors", {}).get("allsky", {})
    if not allsky_cfg.get("enabled") or not allsky_cfg.get("url"):
        return jsonify({"error": "AllSky connector not configured"}), 404
    if not allsky_cfg.get("modules", {}).get("sensor_data", {}).get("enabled"):
        return jsonify({"error": "sensor_data module not enabled"}), 404

    connector = AllSkyConnector(allsky_cfg, connection=connection_for(AllSkyConnector, allsky_cfg, config))
    return jsonify(connector.fetch_sensor_data())


@connectors_allsky_bp.route('/api/connectors/allsky/health', methods=['POST'])
@admin_required
def allsky_test_api():
    """Quick reachability probe of ``{"url": "..."}``, for the test button before saving.

    For administrators, who are the only ones to save a connector. ``outbound.probe`` decides
    which addresses may be probed.
    """
    data = request.get_json(silent=True)
    test_url = str((data.get("url") if isinstance(data, dict) else None) or "").strip()
    if not test_url:
        return jsonify({"reachable": False, "error": "url required"}), 400
    try:
        status = outbound.probe('HEAD', test_url, '/', timeout=5)
        if status == 405:
            status = outbound.probe('GET', test_url, '/', timeout=5)
    except outbound.AddressRefused as refused:
        return jsonify({"reachable": False, "error": refused.reason}), 400
    except requests.RequestException:
        return jsonify({"reachable": False})
    return jsonify({"reachable": status < 500})


@connectors_allsky_bp.route('/api/connectors/allsky/health', methods=['GET'])
@login_required
def allsky_health_api():
    """Run a per-module health check of the saved AllSky instance (cached)."""
    config = load_config()
    allsky_cfg = config.get("connectors", {}).get("allsky", {})
    if not allsky_cfg.get("url"):
        return jsonify({"reachable": False, "modules": {}, "error": "AllSky URL not configured"}), 200

    cached = cache_store._allsky_health_cache
    fresh = request.args.get("fresh") == "1"
    age = time.time() - cached.get("timestamp", 0)
    if not fresh and cached.get("data") and age < _HEALTH_CACHE_TTL:
        return jsonify(cached["data"])

    connection = connection_for(AllSkyConnector, allsky_cfg, config)
    result = AllSkyConnector(allsky_cfg, connection=connection).health_check()
    cache_store._allsky_health_cache["data"] = result
    cache_store._allsky_health_cache["timestamp"] = time.time()
    return jsonify(result)


@connectors_allsky_bp.route('/api/connectors/allsky/urls', methods=['GET'])
@login_required
def allsky_urls_api():
    """Return proxy URLs for all enabled AllSky modules.

    Returns /api/connectors/allsky/proxy?module=<slug> paths so the browser
    never contacts AllSky directly, works behind a reverse proxy / HTTPS.
    """
    config = load_config()
    allsky_cfg = config.get("connectors", {}).get("allsky", {})
    if not allsky_cfg.get("enabled") or not allsky_cfg.get("url"):
        return jsonify({"error": "AllSky connector not configured"}), 404

    date_str = request.args.get("date")
    if date_str and not _ALLSKY_DATE_PATTERN.match(date_str):
        return jsonify({"error": "date must be in YYYYMMDD format"}), 400
    direct_urls = AllSkyConnector(allsky_cfg).get_module_urls(date_str=date_str)

    date_suffix = f"&date={date_str}" if date_str else ""
    proxy_urls = {module: f"/api/connectors/allsky/proxy?module={module}{date_suffix}" for module in direct_urls}
    return jsonify(proxy_urls)


def _media_type(module: str, declared: str) -> str | None:
    """The type to serve a file of ``module`` under, or None when it is not a picture (or a video).

    ``declared`` is what the AllSky web server says; the answer is always one of ``_MODULE_TYPES``.
    """
    accepted = _MODULE_TYPES[module]
    name = declared.split(';')[0].strip().lower()
    if name in _UNNAMED_TYPES:
        return accepted[0]
    name = _OTHER_NAMES.get(name, name)
    return name if name in accepted else None


@connectors_allsky_bp.route('/api/connectors/allsky/proxy', methods=['GET'])
@login_required
def allsky_proxy_api():
    """Proxy an AllSky resource through the backend.

    The browser requests /api/connectors/allsky/proxy?module=<slug>[&date=YYYYMMDD].
    The backend fetches the real AllSky URL and streams it back, so the browser
    only ever talks to MyAstroBoard, no mixed-content or local-network issues.
    Range requests (video seeking) are forwarded transparently.

    Only the picture or the video asked for is handed over: an error page of the AllSky web server,
    or any other kind of content, becomes an error of this route.
    """
    module = request.args.get("module")
    if not module:
        return jsonify({"error": "module parameter required"}), 400

    config = load_config()
    allsky_cfg = config.get("connectors", {}).get("allsky", {})
    if not allsky_cfg.get("enabled") or not allsky_cfg.get("url"):
        return abort(503)

    date_str = request.args.get("date")
    if date_str and not _ALLSKY_DATE_PATTERN.match(date_str):
        return jsonify({"error": "date must be in YYYYMMDD format"}), 400

    direct_urls = AllSkyConnector(allsky_cfg).get_module_urls(date_str=date_str)
    target_url = direct_urls.get(module)
    if not target_url or module not in _MODULE_TYPES:
        return abort(404)

    upstream_headers = {}
    range_header = request.headers.get("Range")
    if range_header:
        upstream_headers["Range"] = range_header

    try:
        r = fetch_from_camera(target_url, timeout=15, headers=upstream_headers)
    except requests.exceptions.Timeout:
        logger.warning("AllSky proxy timeout for module %s", module)
        return abort(504)
    except requests.exceptions.RequestException as exc:
        logger.debug("AllSky proxy error for module %s: %s", module, exc)
        return abort(502)

    if r.status_code not in (200, 206):
        r.close()
        logger.debug("AllSky proxy: HTTP %s for module %s", r.status_code, module)
        return jsonify({"error": "Not available from AllSky"}), r.status_code if r.status_code in (404, 416) else 502

    media_type = _media_type(module, r.headers.get("Content-Type", ""))
    if media_type is None:
        r.close()
        logger.warning("AllSky proxy: the answer for module %s is not a picture or a video", module)
        return jsonify({"error": "Unexpected content from AllSky"}), 502

    proxy_headers = {"Content-Type": media_type}
    for name, expected in _RELAYED_HEADERS.items():
        value = r.headers.get(name, "")
        if expected.fullmatch(value):
            proxy_headers[name] = value

    return Response(
        stream_with_context(outbound.pieces(r, seconds=_PIECE_SECONDS, max_bytes=_MAX_BYTES[media_type.split("/")[0]])),
        status=r.status_code,
        headers=proxy_headers,
    )
