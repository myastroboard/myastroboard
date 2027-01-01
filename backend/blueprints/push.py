"""Web Push notifications Blueprint. Routes: /api/push/*"""

import threading
from collections.abc import Iterator
from contextlib import contextmanager
from typing import TYPE_CHECKING, Any

from flask import Blueprint, jsonify, request

from utils import account_sessions
from utils.auth import get_current_user, login_required, user_manager
from utils.instance_identity import notification_icon
from utils.logging_config import get_logger
from utils.push_subscriptions import MAX_SUBSCRIPTIONS, parse_subscription, push_service

if TYPE_CHECKING:
    from utils.auth import User

logger = get_logger(__name__)

push_bp = Blueprint('push', __name__)

# A test waits for the push services: an account runs one at a time
_testing_accounts: set[str] = set()
_testing_lock = threading.Lock()


@contextmanager
def _only_test_of(user: User) -> Iterator[bool]:
    """Whether this test may run: False while another one of the same account does."""
    with _testing_lock:
        allowed = user.user_id not in _testing_accounts
        _testing_accounts.add(user.user_id)
    try:
        yield allowed
    finally:
        if allowed:
            with _testing_lock:
                _testing_accounts.discard(user.user_id)


def _remove_endpoints(user: User, endpoints: list[str]):
    """Drop the given subscription endpoints from the stored user and from ``user`` itself.

    Goes through ``modify_user`` so the change is applied to the freshest copy
    of the user and never reverts a save another worker made meanwhile.
    """

    def _drop(stored: User):
        stored.push_subscriptions = [s for s in stored.push_subscriptions if s.get('endpoint') not in endpoints]

    user_manager.modify_user(user.user_id, _drop)
    user.push_subscriptions = [s for s in user.push_subscriptions if s.get('endpoint') not in endpoints]


@push_bp.route('/api/push/vapid-public-key', methods=['GET'])
def get_vapid_public_key():
    """Return the VAPID public key needed by the browser to subscribe."""
    try:
        from utils.push_manager import get_vapid_public_key as _get_key

        return jsonify({'public_key': _get_key()})
    except Exception as e:
        logger.error(f"Failed to get VAPID public key: {e}")
        return jsonify({'error': 'Push not available'}), 503


@push_bp.route('/api/push/vapid-config-status', methods=['GET'])
@login_required
def get_vapid_config_status():
    """Return whether the VAPID contact email is properly configured."""
    try:
        from utils.push_manager import get_vapid_contact_status

        return jsonify(get_vapid_contact_status())
    except Exception as e:
        logger.error(f"Failed to get VAPID config status: {e}")
        return jsonify({'ok': False, 'reason': 'error'}), 500


@push_bp.route('/api/push/subscribe', methods=['POST'])
@login_required
def push_subscribe():
    """Send the notifications of the current user to this browser, which has given its subscription.

    ``renewal`` tells that the browser replaced its subscription on its own: it is refused when the
    current session had none.
    """
    try:
        current_user = get_current_user()
        if not current_user:  # pragma: no cover
            return jsonify({'error': 'Authentication required'}), 401

        data = request.json
        subscription = parse_subscription(data.get('subscription')) if isinstance(data, dict) else None
        if subscription is None:
            return jsonify({'error': 'Invalid subscription object'}), 400

        # Sent again at each page load: nothing to write when this session registered it already
        registered = (subscription['endpoint'], account_sessions.session_id())
        if any(
            (known.get('endpoint'), known.get('session_id')) == registered
            for known in current_user.push_subscriptions[-MAX_SUBSCRIPTIONS:]
        ):
            return jsonify({'status': 'subscribed'})

        renewal = data.get('renewal') is True
        if not user_manager.register_push_subscription(current_user.user_id, subscription, renewal=renewal):
            return jsonify({'error': 'This session has no subscription to replace, or has ended'}), 409
        logger.info(f"Push subscription registered for user {current_user.username}")
        return jsonify({'status': 'subscribed'})
    except Exception as e:
        logger.error(f"Error storing push subscription: {e}")
        return jsonify({'error': 'Internal server error'}), 500


@push_bp.route('/api/push/subscriptions', methods=['GET'])
@login_required
def push_list_subscriptions():
    """List push subscriptions for the current user (safe summary, no full endpoints)."""
    try:
        current_user = get_current_user()
        if not current_user:  # pragma: no cover
            return jsonify({'error': 'Authentication required'}), 401

        subs = [
            {
                'index': i,
                'provider': push_service(s.get('endpoint')) or 'other',
                'created_at': s.get('created_at', ''),
                'endpoint_tail': s.get('endpoint', '')[-20:],
            }
            for i, s in enumerate(current_user.push_subscriptions)
        ]
        return jsonify({'subscriptions': subs})
    except Exception as e:
        logger.error(f"Error listing push subscriptions: {e}")
        return jsonify({'error': 'Internal server error'}), 500


@push_bp.route('/api/push/subscriptions', methods=['DELETE'])
@login_required
def push_delete_all_subscriptions():
    """Remove push subscription(s) for the current user.

    With no body (or no ``index``), removes all subscriptions. With a JSON
    body ``{"index": N}`` (matching the ``index`` returned by the GET list),
    removes only that one subscription.
    """
    try:
        current_user = get_current_user()
        if not current_user:  # pragma: no cover
            return jsonify({'error': 'Authentication required'}), 401

        data = request.get_json(silent=True) or {}
        index = data.get('index')

        if index is None:

            def _clear(user: User):
                count = len(user.push_subscriptions)
                user.push_subscriptions = []
                return count

            count = user_manager.modify_user(current_user.user_id, _clear) or 0
            logger.info(f"All {count} push subscription(s) removed for {current_user.username}")
            return jsonify({'removed': count})

        if not isinstance(index, int) or not (0 <= index < len(current_user.push_subscriptions)):
            return jsonify({'error': 'Invalid subscription index'}), 400

        # The index refers to the list the client was shown, so remove that
        # subscription by endpoint in case the stored list has shifted since.
        target_endpoint = current_user.push_subscriptions[index].get('endpoint')

        def _remove(user: User):
            user.push_subscriptions = [s for s in user.push_subscriptions if s.get('endpoint') != target_endpoint]

        user_manager.modify_user(current_user.user_id, _remove)
        logger.info(f"Push subscription at index {index} removed for {current_user.username}")
        return jsonify({'removed': 1})
    except Exception as e:
        logger.error(f"Error removing push subscriptions: {e}")
        return jsonify({'error': 'Internal server error'}), 500


@push_bp.route('/api/push/test/<trigger_id>', methods=['POST'])
@login_required
def push_test_trigger(trigger_id: str):
    """Fire a realistic test push for a specific trigger (N1-N12), bypassing condition checks."""
    _TRIGGER_PAYLOADS = {
        'N1': ('push_n1_title', 'push_n1_body', {'minutes': 14}, '/#skytonight/plan-my-night', 'normal'),
        'N2': ('push_n2_title', 'push_n2_body', {'name': 'M42', 'minutes': 4}, '/#skytonight/plan-my-night', 'normal'),
        'N3': ('push_n3_title', 'push_n3_solar_body', {'minutes': 8}, '/#spaceflight/iss', 'high'),
        'N4': ('push_n4_title', 'push_n4_body', {'minutes': 28}, '/#forecast-astro/moon', 'normal'),
        'N5': ('push_n5_title', 'push_n5_body', {'minutes': 22}, '/#forecast-astro/sun', 'normal'),
        'N6': (
            'push_n6_title',
            'push_n6_body',
            {'minutes': 18, 'time': '23:45'},
            '/#forecast-astro/astro-weather',
            'normal',
        ),
        'N7': ('push_n7_title', 'push_n7_body', {'kp': '6.3', 'visibility': 'Good'}, '/#forecast-astro/aurora', 'high'),
        'N8': ('push_n8_title', 'push_n8_solar_body', {'minutes': 8}, '/#spaceflight/orbital-stations', 'high'),
        'N9': (
            'push_n9_title',
            'push_n9_body',
            {'title': 'Perseids Meteor Shower', 'days': 2},
            '/#forecast-astro/calendar',
            'normal',
        ),
        'N10': (
            'push_n10_title',
            'push_n10_body',
            {'score': '8.2', 'hours': '6.5'},
            '/#forecast-astro/astro-weather',
            'normal',
        ),
        'N11': (
            'push_n11_title',
            'push_n11_body',
            {'time': '21:40', 'hours': 5, 'altitude': 24},
            '/#forecast-astro/calendar',
            'normal',
        ),
        'N12': (
            'push_n12_title_supernova',
            'push_n12_body',
            {'name': 'SN 2023ixf (M 101)', 'magnitude': '14.9', 'altitude': 62, 'time': '23:40'},
            '/#skytonight/skytonight-transients',
            'normal',
        ),
    }
    try:
        current_user = get_current_user()
        if not current_user:  # pragma: no cover
            return jsonify({'error': 'Authentication required'}), 401
        if trigger_id not in _TRIGGER_PAYLOADS:
            return jsonify({'error': f'Unknown trigger. Valid: {list(_TRIGGER_PAYLOADS)}'}), 400
        if not current_user.push_subscriptions:
            return jsonify({'error': 'No push subscriptions for this user'}), 400

        from utils.i18n_utils import get_translated_message
        from utils.push_manager import DeliveryRound

        lang = current_user.preferences.get('language', 'en')

        def t(key: str, **params: Any):
            return get_translated_message(f'settings.{key}', language=lang, **params)

        title_key, body_key, body_params, url, urgency = _TRIGGER_PAYLOADS[trigger_id]
        if trigger_id == 'N10':
            body_params['night'] = get_translated_message('week_outlook.night_names.tomorrow', language=lang)
        if trigger_id == 'N11':
            body_params['title'] = get_translated_message(
                'events_api.planetary.occultation_title', language=lang, planet='Regulus'
            )
        payload = {
            'title': t(title_key),
            'body': t(body_key, **body_params),
            'icon': notification_icon(),
            'badge': '/static/ico/android/launchericon-72x72.png',
            'tag': f'{trigger_id}-test',
            'data': {'url': url},
        }

        n = len(current_user.push_subscriptions)
        with _only_test_of(current_user) as allowed:
            if not allowed:
                return jsonify({'error': 'A test is already running'}), 429
            delivered, dead_endpoints = DeliveryRound().send(
                current_user.user_id, current_user.push_subscriptions, payload, 300, urgency
            )

        if dead_endpoints:
            _remove_endpoints(current_user, dead_endpoints)

        logger.info(
            f"Test push [{trigger_id}] for {current_user.username}: {delivered}/{n} delivered - {payload['body']}"
        )
        return jsonify(
            {
                'trigger': trigger_id,
                'delivered': delivered,
                'total': n,
                'title': payload['title'],
                'body': payload['body'],
            }
        )
    except Exception as e:
        logger.error(f"Error sending test push [{trigger_id}]: {e}")
        return jsonify({'error': 'Internal server error'}), 500


@push_bp.route('/api/push/test', methods=['POST'])
@login_required
def push_test():
    """Send an immediate test push to the current user (all subscriptions)."""
    try:
        current_user = get_current_user()
        if not current_user:  # pragma: no cover
            return jsonify({'error': 'Authentication required'}), 401
        if not current_user.push_subscriptions:
            return jsonify({'error': 'No push subscriptions for this user'}), 400

        from utils.push_manager import DeliveryRound

        payload = {
            'title': 'MyAstroBoard test',
            'body': 'Push notifications are working!',
            'icon': notification_icon(),
            'badge': '/static/ico/android/launchericon-72x72.png',
            'tag': 'push-test',
            'data': {'url': '/#my-settings/notifications'},
        }
        n = len(current_user.push_subscriptions)
        with _only_test_of(current_user) as allowed:
            if not allowed:
                return jsonify({'error': 'A test is already running'}), 429
            delivered, dead_endpoints = DeliveryRound().send(
                current_user.user_id, current_user.push_subscriptions, payload, 60, 'high'
            )
        if dead_endpoints:
            _remove_endpoints(current_user, dead_endpoints)
            logger.info(f"Removed {len(dead_endpoints)} dead subscription(s) for {current_user.username}")
        logger.info(f"Test push for {current_user.username}: {delivered}/{n} delivered")
        return jsonify({'delivered': delivered, 'total': n, 'cleaned': len(dead_endpoints)})
    except Exception:
        logger.error("Error sending test push", exc_info=True)
        return jsonify({'error': 'Internal server error'}), 500


@push_bp.route('/api/push/unsubscribe', methods=['DELETE'])
@login_required
def push_unsubscribe():
    """Stop sending notifications to a browser, which gives its endpoint.

    Whichever account they were from: the member who used this browser before may not have signed out.
    Only that browser and the server know its endpoint.
    """
    try:
        current_user = get_current_user()
        if not current_user:  # pragma: no cover
            return jsonify({'error': 'Authentication required'}), 401

        data = request.json
        endpoint = data.get('endpoint') if isinstance(data, dict) else None
        if not isinstance(endpoint, str) or not endpoint:
            return jsonify({'error': 'endpoint is required'}), 400

        if user_manager.forget_push_endpoint(endpoint):
            logger.info(f"Push subscription removed by user {current_user.username}")

        return jsonify({'status': 'unsubscribed'})
    except Exception as e:
        logger.error(f"Error removing push subscription: {e}")
        return jsonify({'error': 'Internal server error'}), 500
