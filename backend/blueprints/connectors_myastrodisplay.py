"""MyAstroDisplay Blueprint. Routes: /api/myastrodisplay/*

Two audiences, one switch: while the connector is disabled (its default) every route here
answers 404, so an instance that does not use the screens exposes nothing more.

- **The screen** (no session cookie) - ``/api/myastrodisplay/v1/*``, the versioned contract
  of docs/MYASTRODISPLAY_API.md: ``info`` (discovery), ``pair/start`` and ``pair/poll`` (pairing),
  ``summary`` (the one regular call, with its device token in ``Authorization: Bearer``,
  never in the URL). A device token opens these routes only: the session-based API ignores it.
- **The browser** (signed in) - ``/api/myastrodisplay/devices*``: each user claims a pairing
  code, renames their screens, picks what location they follow, revokes them
  (My settings -> My screens). An admin also lists and revokes everybody's.

Rate limits (``utils/rate_limit``, per worker): 5 pairing attempts per minute per client network, on both
sides; one summary per 30 s per device; a 429 carries ``Retry-After``.
"""

from typing import Any

from flask import Blueprint, Response, current_app, jsonify, request

from connectors import myastrodisplay_devices as devices
from connectors.myastrodisplay_connector import MyAstroDisplayConnector
from connectors.myastrodisplay_fixture import apply_fixture
from connectors.myastrodisplay_summary import (
    API_VERSION,
    SETUP_LABEL_KEYS,
    SummaryNotReady,
    build_summary,
    etag,
    labels,
    resolve_locations,
)
from utils import account_sessions
from utils.auth import admin_required, get_current_user, login_required, user_manager
from utils.i18n_utils import DEFAULT_LANGUAGE, SUPPORTED_LANGUAGES
from utils.ingress import external_base_url
from utils.logging_config import get_logger
from utils.rate_limit import SlidingWindowCounter, client_network
from utils.repo_config import get_locations_for_user, load_config

logger = get_logger(__name__)

connectors_myastrodisplay_bp = Blueprint('connectors_myastrodisplay', __name__)

SUPPORTED_API_VERSIONS = [API_VERSION]
# How often a screen should poll pair/poll while its code is displayed (seconds)
PAIR_POLL_INTERVAL_S = 5
NOT_READY_RETRY_S = 60
# Too many pairings pending: the oldest expire within PAIRING_TTL_S, retrying every minute is enough
PAIR_BUSY_RETRY_S = 60

_pair_attempts = SlidingWindowCounter(max_events=5, window_seconds=60)
_pair_polls = SlidingWindowCounter(max_events=30, window_seconds=60)
_summary_polls = SlidingWindowCounter(max_events=1, window_seconds=30)


def _connector(config: dict[str, Any] | None = None) -> MyAstroDisplayConnector:
    config = config if config is not None else load_config()
    return MyAstroDisplayConnector((config.get('connectors') or {}).get(MyAstroDisplayConnector.name) or {})


def _not_found():
    return jsonify({'error': 'not found'}), 404


def _too_many(counter: SlidingWindowCounter, key: str):
    response = jsonify({'error': 'rate limited'})
    response.status_code = 429
    response.headers['Retry-After'] = str(counter.retry_after(key) or 1)
    return response


def _limited(counter: SlidingWindowCounter, key: str) -> bool:
    """True when ``key`` is over the limit; otherwise counts this request."""
    if counter.exceeded(key):
        return True
    counter.record(key)
    return False


def _client_network() -> str:
    return client_network(request.remote_addr)


def _bearer() -> str | None:
    header = request.headers.get('Authorization', '')
    scheme, _, value = header.partition(' ')
    if scheme.lower() != 'bearer' or not value.strip():
        return None
    return value.strip()


def _requested_language() -> str:
    """``?lang=`` first, then the best supported Accept-Language entry, then English."""
    wanted = (request.args.get('lang') or '').split('-')[0].lower()
    if wanted in SUPPORTED_LANGUAGES:
        return wanted
    return request.accept_languages.best_match(SUPPORTED_LANGUAGES) or DEFAULT_LANGUAGE


def _server_version() -> str:
    try:
        from utils.txtconf_loader import get_repo_version

        return str(get_repo_version() or '')
    except Exception:
        return ''


# --- Screen side (cookieless, versioned) --------------------------------------------------------


@connectors_myastrodisplay_bp.route('/api/myastrodisplay/v1/info', methods=['GET'])
def device_info():
    """Discovery: is this a MyAstroBoard with the connector on, and which API versions it speaks."""
    connector = _connector()
    if not connector.is_enabled():
        return _not_found()
    return jsonify(
        {
            'server': 'myastroboard',
            'server_version': _server_version(),
            'api': API_VERSION,
            'api_versions': SUPPORTED_API_VERSIONS,
            'enabled': True,
            'poll_interval_s': connector.settings()['poll_interval_s'],
            'labels': labels(_requested_language(), SETUP_LABEL_KEYS),
        }
    )


@connectors_myastrodisplay_bp.route('/api/myastrodisplay/v1/pair/start', methods=['POST'])
def device_pair_start():
    """Open a pairing: a 6-digit code to display, and a secret the screen keeps to poll with."""
    if not _connector().is_enabled():
        return _not_found()
    key = f'start|{_client_network()}'
    if _limited(_pair_attempts, key):
        return _too_many(_pair_attempts, key)
    payload = request.get_json(silent=True) or {}
    try:
        pairing = devices.start_pairing(payload.get('firmware'), payload.get('hardware'), _client_network())
    except devices.PairingError as exc:
        response = jsonify({'error': exc.code})
        response.status_code = 503
        response.headers['Retry-After'] = str(PAIR_BUSY_RETRY_S)
        return response
    return jsonify({**pairing, 'poll_interval_s': PAIR_POLL_INTERVAL_S}), 201


@connectors_myastrodisplay_bp.route('/api/myastrodisplay/v1/pair/poll', methods=['GET'])
def device_pair_poll():
    """202 while the code waits for its user, 200 with the token once (then never again), 410 expired."""
    connector = _connector()
    if not connector.is_enabled():
        return _not_found()
    key = f'poll|{_client_network()}'
    if _limited(_pair_polls, key):
        return _too_many(_pair_polls, key)
    result = devices.poll_pairing(_bearer(), connector.settings()['max_devices_per_user'])
    status = result['status']
    if status == 'paired':
        return jsonify(result), 200
    if status == 'pending':
        return jsonify(result), 202
    return jsonify(result), 410


@connectors_myastrodisplay_bp.route('/api/myastrodisplay/v1/summary', methods=['GET'])
def device_summary():
    """Everything the screen shows, for its own user and location; 304 when unchanged."""
    config = load_config()
    connector = _connector(config)
    if not connector.is_enabled():
        return _not_found()
    found = devices.authenticate(_bearer())
    if found is None:
        return jsonify({'error': 'unauthorized'}), 401
    user_id, device = found
    user = user_manager.get_user_by_id(user_id)
    if user is None:
        return jsonify({'error': 'unauthorized'}), 401

    key = f"summary|{device.get('id')}"
    if _limited(_summary_polls, key):
        return _too_many(_summary_polls, key)
    devices.touch_device(user_id, device, request.headers.get('X-MyAstroDisplay-Firmware'))

    try:
        summary = build_summary(config, user, device, connector.settings()['poll_interval_s'])
        # Development servers only (debug mode and a fixture file): made-up events and plan
        summary = apply_fixture(summary, current_app.debug)
    except SummaryNotReady:
        response = jsonify({'error': 'not ready'})
        response.status_code = 503
        response.headers['Retry-After'] = str(NOT_READY_RETRY_S)
        return response
    except Exception:
        logger.exception(f"MyAstroDisplay: summary of device {device.get('id')} failed")
        return jsonify({'error': 'Internal server error'}), 500

    tag = etag(summary)
    headers = {'ETag': tag, 'Cache-Control': 'no-cache'}
    if tag in [t.strip() for t in request.headers.get('If-None-Match', '').split(',')]:
        return Response(status=304, headers=headers)
    response = jsonify(summary)
    response.headers.update(headers)
    return response


# --- Browser side (signed in) -------------------------------------------------------------------


def _device_view(config: dict[str, Any], user: Any, device: dict[str, Any]) -> dict[str, Any]:
    """A device as My screens shows it: no token hash, plus the location mode in effect."""
    view = devices.public_device(device)
    view['display'] = devices.display_settings(device)
    try:
        mode, locations = resolve_locations(config, user, device)
        view['effective_location_mode'] = mode
        view['effective_location_ids'] = [loc.get('id') for loc in locations]
    except Exception as exc:
        logger.debug(f"MyAstroDisplay: locations of device {device.get('id')} unresolved: {exc}")
    return view


@connectors_myastrodisplay_bp.route('/api/myastrodisplay/devices', methods=['GET'])
@login_required
def list_my_devices():
    """The signed-in user's screens and the locations they can point one at."""
    config = load_config()
    connector = _connector(config)
    if not connector.is_enabled():
        return _not_found()
    user = get_current_user()
    if user is None:  # pragma: no cover - login_required already checked
        return jsonify({'error': 'User not authenticated'}), 401
    settings = connector.settings()
    return jsonify(
        {
            'devices': [_device_view(config, user, d) for d in devices.list_devices(user.user_id)],
            'locations': [
                {'id': loc.get('id'), 'name': loc.get('name')} for loc in get_locations_for_user(config, user)
            ],
            'max_devices': settings['max_devices_per_user'],
            'poll_interval_s': settings['poll_interval_s'],
            'is_admin': user.is_admin(),
            # The address to type in the screen's setup portal; None under HA ingress without an
            # External base URL (the ingress address needs a Home Assistant login).
            'server_url': external_base_url(),
        }
    )


@connectors_myastrodisplay_bp.route('/api/myastrodisplay/devices/pair', methods=['POST'])
@login_required
def claim_pairing_code():
    """Claim the code a screen displays; the screen collects its token on its next poll."""
    config = load_config()
    connector = _connector(config)
    if not connector.is_enabled():
        return _not_found()
    user = get_current_user()
    if user is None:  # pragma: no cover - login_required already checked
        return jsonify({'error': 'User not authenticated'}), 401
    key = f'claim|{_client_network()}'
    if _limited(_pair_attempts, key):
        return _too_many(_pair_attempts, key)
    payload = request.get_json(silent=True) or {}
    try:
        devices.confirm_pairing(
            user.user_id,
            account_sessions.session_version(),
            payload.get('code'),
            payload.get('name'),
            connector.settings()['max_devices_per_user'],
        )
    except devices.PairingError as exc:
        status = 409 if exc.code == 'too_many_devices' else 400
        return jsonify({'error': exc.code}), status
    return jsonify({'status': 'claimed'}), 201


@connectors_myastrodisplay_bp.route('/api/myastrodisplay/devices/<device_id>', methods=['PATCH'])
@login_required
def update_my_device(device_id: str):
    """Rename one of the user's screens, change the location it follows and/or its display settings."""
    config = load_config()
    if not _connector(config).is_enabled():
        return _not_found()
    user = get_current_user()
    if user is None:  # pragma: no cover - login_required already checked
        return jsonify({'error': 'User not authenticated'}), 401
    payload = request.get_json(silent=True) or {}

    location = None
    if 'location_mode' in payload:
        allowed = [str(loc.get('id')) for loc in get_locations_for_user(config, user)]
        location = devices.validate_location_choice(payload.get('location_mode'), payload.get('location_ids'), allowed)
        if location is None:
            return jsonify({'error': 'invalid_location'}), 400
    display = None
    if 'display' in payload:
        display = devices.validate_display(payload.get('display'))
        if display is None:
            return jsonify({'error': 'invalid_display'}), 400
    name = payload.get('name')
    if name is not None and not devices.clip_text(name, devices.NAME_MAX_LEN):
        return jsonify({'error': 'invalid_name'}), 400

    updated = devices.update_device(user.user_id, device_id, name=name, location=location, display=display)
    if updated is None:
        return _not_found()
    return jsonify({'status': 'success', 'device': _device_view(config, user, updated)})


@connectors_myastrodisplay_bp.route('/api/myastrodisplay/devices/<device_id>', methods=['DELETE'])
@login_required
def revoke_my_device(device_id: str):
    """Revoke one of the user's screens: its token stops working at once."""
    if not _connector().is_enabled():
        return _not_found()
    user = get_current_user()
    if user is None:  # pragma: no cover - login_required already checked
        return jsonify({'error': 'User not authenticated'}), 401
    if not devices.revoke_device(user.user_id, device_id):
        return _not_found()
    return jsonify({'status': 'success'})


@connectors_myastrodisplay_bp.route('/api/myastrodisplay/admin/devices', methods=['GET'])
@admin_required
def list_all_devices():
    """Every screen of the instance, with its owner's display name (admin)."""
    if not _connector().is_enabled():
        return _not_found()
    names = user_manager.display_names_by_id()
    return jsonify(
        {
            'devices': [
                {**devices.public_device(d), 'user_id': user_id, 'owner': names.get(user_id, '')}
                for user_id, d in devices.list_all_devices()
            ]
        }
    )


@connectors_myastrodisplay_bp.route('/api/myastrodisplay/admin/devices/<user_id>/<device_id>', methods=['DELETE'])
@admin_required
def revoke_any_device(user_id: str, device_id: str):
    """Revoke anybody's screen (admin)."""
    if not _connector().is_enabled():
        return _not_found()
    if not devices.revoke_device(user_id, device_id):
        return _not_found()
    return jsonify({'status': 'success'})
