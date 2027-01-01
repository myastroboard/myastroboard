"""Route inventory test - v1.0 API stability contract.

Fails if any route is added, removed, renamed, or changes its HTTP method.
To update intentionally: modify EXPECTED_ROUTES below and document the
breaking change in CHANGELOG.md (## [Unreleased]).
"""

import sys
import types

import pytest

if 'psutil' not in sys.modules:
    sys.modules['psutil'] = types.ModuleType('psutil')

from app import app

EXPECTED_ROUTES = {
    # --- static / pages ---
    ('/', ('GET',)),
    ('/login', ('GET',)),
    ('/manifest.webmanifest', ('GET',)),
    ('/manifest.<lang>.webmanifest', ('GET',)),
    ('/offline.html', ('GET',)),
    ('/privacy', ('GET',)),
    ('/instance/<variant>.png', ('GET',)),
    ('/robots.txt', ('GET',)),
    # --- public pages, readable without an account (v1.11) ---
    ('/u/<slug>', ('GET',)),
    ('/u/<slug>/sky', ('GET',)),
    ('/u/<slug>/photos/<public_id>/<size>', ('GET',)),
    ('/static/<path:filename>', ('GET',)),
    ('/sw.js', ('GET',)),
    # --- auth ---
    ('/api/auth/2fa/confirm', ('POST',)),
    ('/api/auth/2fa/disable', ('POST',)),
    ('/api/auth/2fa/setup', ('POST',)),
    ('/api/auth/change-password', ('POST',)),
    ('/api/auth/login', ('POST',)),
    ('/api/auth/login/verify-2fa', ('POST',)),
    ('/api/auth/logout', ('POST',)),
    ('/api/auth/preferences', ('GET',)),
    ('/api/auth/preferences', ('PUT',)),
    ('/api/auth/security-settings', ('GET',)),
    ('/api/auth/security-settings', ('POST',)),
    ('/api/auth/status', ('GET',)),
    # --- push notifications ---
    ('/api/push/subscribe', ('POST',)),
    ('/api/push/subscriptions', ('DELETE',)),
    ('/api/push/subscriptions', ('GET',)),
    ('/api/push/test', ('POST',)),
    ('/api/push/test/<trigger_id>', ('POST',)),
    ('/api/push/unsubscribe', ('DELETE',)),
    ('/api/push/vapid-config-status', ('GET',)),
    ('/api/push/vapid-public-key', ('GET',)),
    # --- users ---
    ('/api/users', ('GET',)),
    ('/api/users', ('POST',)),
    ('/api/users/<user_id>', ('DELETE',)),
    ('/api/users/<user_id>', ('PUT',)),
    ('/api/users/<user_id>/2fa', ('DELETE',)),
    ('/api/users/<user_id>/export', ('GET',)),
    ('/api/users/me/export', ('GET',)),
    # --- config ---
    ('/api/config', ('GET',)),
    ('/api/config', ('POST',)),
    ('/api/config/export', ('GET',)),
    # --- locations (multi-location profiles, v1.2 - see CHANGELOG.md) ---
    ('/api/locations', ('GET',)),
    ('/api/locations', ('POST',)),
    ('/api/locations/<location_id>', ('PUT',)),
    ('/api/locations/<location_id>', ('DELETE',)),
    ('/api/locations/<location_id>/references', ('GET',)),
    ('/api/locations/<location_id>/attribute', ('POST',)),
    ('/api/locations/mine', ('GET',)),
    ('/api/locations/active', ('POST',)),
    # --- admin ---
    ('/api/admin/app-settings', ('GET',)),
    ('/api/admin/app-settings', ('POST',)),
    ('/api/admin/instance/logo', ('POST',)),
    ('/api/admin/instance/logo', ('DELETE',)),
    ('/api/admin/privacy/strip-picture-metadata', ('POST',)),
    ('/api/admin/restart', ('POST',)),
    ('/api/admin/database/integrity-check', ('POST',)),
    ('/api/admin/migration-backups', ('GET',)),
    ('/api/admin/migration-backups', ('DELETE',)),
    ('/api/admin/migration-backups/report', ('GET',)),
    # --- system ---
    ('/api/backup/download', ('GET',)),
    ('/api/backup/restore', ('POST',)),
    ('/api/cache', ('GET',)),
    ('/api/convert-coordinates', ('POST',)),
    ('/api/health', ('GET',)),
    ('/api/logs', ('GET',)),
    ('/api/logs/clear', ('POST',)),
    ('/api/logs/export', ('GET',)),
    ('/api/logs/level', ('GET',)),
    ('/api/map-tiles/fonts/<fontstack>/<glyph_range>.pbf', ('GET',)),
    ('/api/map-tiles/raster/<int:z>/<int:x>/<int:y>.png', ('GET',)),
    ('/api/map-tiles/vector/<int:z>/<int:x>/<int:y>.mvt', ('GET',)),
    ('/api/metrics', ('GET',)),
    ('/api/timezones', ('GET',)),
    ('/api/version', ('GET',)),
    ('/api/version/check-updates', ('GET',)),
    ('/health', ('GET',)),
    # --- weather ---
    ('/api/weather/alerts', ('GET',)),
    ('/api/weather/astro-analysis', ('GET',)),
    ('/api/weather/astro-current', ('GET',)),
    ('/api/weather/forecast', ('GET',)),
    # --- astronomy ---
    ('/api/astro/horizon-graph', ('GET',)),
    ('/api/astro/sidereal-time', ('GET',)),
    ('/api/aurora/predictions', ('GET',)),
    ('/api/moon/dark-window', ('GET',)),
    ('/api/moon/next-7-nights', ('GET',)),
    ('/api/moon/next-eclipse', ('GET',)),
    ('/api/moon/phase-calendar', ('GET',)),
    ('/api/moon/tonight', ('GET',)),
    ('/api/planets/tonight', ('GET',)),
    ('/api/planets/imaging', ('GET',)),
    ('/api/moon/report', ('GET',)),
    ('/api/object/<path:identifier>', ('GET',)),
    ('/api/seeing-forecast', ('GET',)),
    ('/api/week-outlook', ('GET',)),
    ('/api/week-outlook/<night>/targets', ('GET',)),
    ('/api/sky-widget', ('GET',)),
    ('/api/skyquality', ('GET',)),
    ('/api/sun/next-eclipse', ('GET',)),
    ('/api/sun/today', ('GET',)),
    ('/api/tonight/best-window', ('GET',)),
    # --- events ---
    ('/api/events/phenomena', ('GET',)),
    ('/api/events/planetary', ('GET',)),
    ('/api/events/solarsystem', ('GET',)),
    ('/api/events/upcoming', ('GET',)),
    # --- ISS / spaceflight ---
    ('/api/css/celestrak/restart', ('POST',)),
    ('/api/css/location', ('GET',)),
    ('/api/css/passes', ('GET',)),
    ('/api/iss/celestrak/restart', ('POST',)),
    ('/api/iss/location', ('GET',)),
    ('/api/iss/passes', ('GET',)),
    ('/api/spaceflight/astronauts', ('GET',)),
    ('/api/spaceflight/events', ('GET',)),
    ('/api/spaceflight/img/<filename>', ('GET',)),
    ('/api/spaceflight/launch/<launch_id>/vidurls', ('GET',)),
    ('/api/spaceflight/launches', ('GET',)),
    # --- i18n ---
    ('/api/translate/on-demand', ('POST',)),
    # --- plan my night ---
    ('/api/plan-my-night', ('GET',)),
    ('/api/plan-my-night', ('PATCH',)),
    ('/api/plan-my-night/clear', ('DELETE',)),
    ('/api/plan-my-night/clear-all', ('DELETE',)),
    ('/api/plan-my-night/export.csv', ('GET',)),
    ('/api/plan-my-night/export.pdf', ('GET',)),
    ('/api/plan-my-night/list', ('GET',)),
    ('/api/plan-my-night/optimize', ('GET',)),
    ('/api/plan-my-night/optimize/apply', ('POST',)),
    ('/api/plan-my-night/targets', ('POST',)),
    ('/api/plan-my-night/targets/<entry_id>', ('DELETE',)),
    ('/api/plan-my-night/targets/<entry_id>', ('PUT',)),
    ('/api/plan-my-night/targets/<entry_id>/add-to-astrodex', ('POST',)),
    ('/api/plan-my-night/targets/<entry_id>/reorder', ('POST',)),
    # --- beginner catalog ---
    ('/api/beginner-catalog', ('GET',)),
    ('/api/object-image/<filename>', ('GET',)),
    # --- astrodex ---
    ('/api/astrodex', ('GET',)),
    ('/api/astrodex/catalogue-lookup', ('GET',)),
    ('/api/astrodex/check/<item_name>', ('GET',)),
    ('/api/astrodex/collection', ('GET',)),
    ('/api/astrodex/collection/catalogues', ('GET',)),
    ('/api/astrodex/constellations', ('GET',)),
    ('/api/astrodex/images/<filename>', ('GET',)),
    ('/api/astrodex/items', ('POST',)),
    ('/api/astrodex/items/<item_id>', ('DELETE',)),
    ('/api/astrodex/items/<item_id>', ('GET',)),
    ('/api/astrodex/items/<item_id>', ('PUT',)),
    ('/api/astrodex/items/<item_id>/catalogue-name', ('POST',)),
    ('/api/astrodex/items/<item_id>/pictures', ('POST',)),
    ('/api/astrodex/items/<item_id>/pictures/<picture_id>', ('DELETE',)),
    ('/api/astrodex/items/<item_id>/pictures/<picture_id>', ('PUT',)),
    ('/api/astrodex/items/<item_id>/pictures/<picture_id>/main', ('POST',)),
    ('/api/astrodex/items/<item_id>/pictures/<picture_id>/public', ('PUT',)),
    ('/api/astrodex/map', ('GET',)),
    ('/api/astrodex/stream/<user_id>/<token>/current.jpg', ('GET',)),
    ('/api/astrodex/stream/shared/<token>/current.jpg', ('GET',)),
    ('/api/astrodex/stream/urls', ('GET',)),
    ('/api/astrodex/upload', ('POST',)),
    # --- MyAstroDisplay connector (desk screen; 404 while the connector is disabled) ---
    ('/api/myastrodisplay/v1/info', ('GET',)),
    ('/api/myastrodisplay/v1/pair/start', ('POST',)),
    ('/api/myastrodisplay/v1/pair/poll', ('GET',)),
    ('/api/myastrodisplay/v1/summary', ('GET',)),
    ('/api/myastrodisplay/devices', ('GET',)),
    ('/api/myastrodisplay/devices/pair', ('POST',)),
    ('/api/myastrodisplay/devices/<device_id>', ('PATCH',)),
    ('/api/myastrodisplay/devices/<device_id>', ('DELETE',)),
    ('/api/myastrodisplay/admin/devices', ('GET',)),
    ('/api/myastrodisplay/admin/devices/<user_id>/<device_id>', ('DELETE',)),
    # --- myastroshine integration (Astrodex <-> MyAstroShine) ---
    ('/api/astrodex/integration/status', ('GET',)),
    ('/api/astrodex/integration/handoff', ('POST',)),
    ('/api/astrodex/integration/source', ('GET',)),
    ('/api/astrodex/integration/source/image', ('GET',)),
    ('/api/astrodex/integration/enhanced', ('POST',)),
    # --- observation log (v1.3) ---
    ('/api/observation-sessions', ('GET',)),
    ('/api/observation-sessions', ('POST',)),
    ('/api/observation-sessions/from-plan', ('POST',)),
    ('/api/observation-sessions/<session_id>', ('DELETE',)),
    ('/api/observation-sessions/<session_id>', ('GET',)),
    ('/api/observation-sessions/<session_id>', ('PUT',)),
    ('/api/observation-sessions/<session_id>/entries', ('POST',)),
    ('/api/observation-sessions/<session_id>/entries/<entry_id>', ('DELETE',)),
    ('/api/observation-sessions/<session_id>/entries/<entry_id>', ('PUT',)),
    ('/api/observation-sessions/<session_id>/entries/<entry_id>/astrodex-picture', ('POST',)),
    ('/api/observation-sessions/<session_id>/attachments', ('POST',)),
    ('/api/observation-sessions/<session_id>/attachments/<attachment_id>', ('DELETE',)),
    ('/api/observation-sessions/<session_id>/attachments/<attachment_id>', ('PUT',)),
    ('/api/observation-sessions/attachments/<filename>', ('GET',)),
    ('/api/observation-sessions/<session_id>/export.pdf', ('GET',)),
    ('/api/observation-sessions/<session_id>/nights', ('POST',)),
    ('/api/observation-sessions/<session_id>/nights/<night_id>', ('DELETE',)),
    ('/api/observation-sessions/<session_id>/nights/<night_id>', ('PUT',)),
    ('/api/observation-sessions/export.pdf', ('GET',)),
    # --- session analytics (v1.5) ---
    ('/api/session-analytics/summary', ('GET',)),
    ('/api/session-analytics/sky-coverage', ('GET',)),
    ('/api/session-analytics/conditions', ('GET',)),
    ('/api/session-analytics/best-months', ('GET',)),
    # --- my progress (v1.9) ---
    ('/api/session-analytics/year-review', ('GET',)),
    ('/api/achievements', ('GET',)),
    ('/api/achievements/seen', ('POST',)),
    ('/api/achievements/challenges', ('GET',)),
    ('/api/achievements/missing-tonight', ('GET',)),
    # --- profile and community ---
    ('/api/profile', ('GET',)),
    ('/api/profile', ('PUT',)),
    ('/api/profile/avatar', ('POST',)),
    ('/api/profile/avatar', ('DELETE',)),
    ('/api/profile/public-page', ('GET',)),
    ('/api/profile/public-page', ('PUT',)),
    ('/api/users/<user_id>/avatar', ('GET',)),
    ('/api/users/<user_id>/profile', ('DELETE',)),
    ('/api/community/members', ('GET',)),
    ('/api/community/members/<user_id>', ('GET',)),
    ('/api/community/activity', ('GET',)),
    # --- wishlist (v1.5) ---
    ('/api/wishlist', ('GET',)),
    ('/api/wishlist', ('POST',)),
    ('/api/wishlist/<item_id>', ('DELETE',)),
    ('/api/wishlist/<item_id>', ('PATCH',)),
    ('/api/wishlist/archive-captured', ('POST',)),
    # --- imaging projects (v1.10) ---
    ('/api/observation-sessions/import/preview', ('POST',)),
    ('/api/observation-sessions/import', ('POST',)),
    ('/api/fits-mappings', ('GET',)),
    ('/api/fits-mappings/<kind>/<mapping_id>', ('DELETE',)),
    ('/api/imaging-projects', ('GET',)),
    ('/api/imaging-projects', ('POST',)),
    ('/api/imaging-projects/tonight', ('GET',)),
    ('/api/imaging-projects/<project_id>', ('GET',)),
    ('/api/imaging-projects/<project_id>', ('PATCH',)),
    ('/api/imaging-projects/<project_id>', ('DELETE',)),
    ('/api/imaging-projects/<project_id>/framing', ('PUT',)),
    ('/api/imaging-projects/<project_id>/framing', ('DELETE',)),
    # --- equipment ---
    ('/api/equipment/accessories', ('GET',)),
    ('/api/equipment/accessories', ('POST',)),
    ('/api/equipment/accessories/<accessory_id>', ('DELETE',)),
    ('/api/equipment/accessories/<accessory_id>', ('GET',)),
    ('/api/equipment/accessories/<accessory_id>', ('PUT',)),
    ('/api/equipment/cameras', ('GET',)),
    ('/api/equipment/cameras', ('POST',)),
    ('/api/equipment/cameras/<camera_id>', ('DELETE',)),
    ('/api/equipment/cameras/<camera_id>', ('GET',)),
    ('/api/equipment/cameras/<camera_id>', ('PUT',)),
    ('/api/equipment/combinations', ('GET',)),
    ('/api/equipment/combinations', ('POST',)),
    ('/api/equipment/combinations/<combination_id>', ('DELETE',)),
    ('/api/equipment/combinations/<combination_id>', ('GET',)),
    ('/api/equipment/combinations/<combination_id>', ('PUT',)),
    ('/api/equipment/filters', ('GET',)),
    ('/api/equipment/filters', ('POST',)),
    ('/api/equipment/filters/<filter_id>', ('DELETE',)),
    ('/api/equipment/filters/<filter_id>', ('GET',)),
    ('/api/equipment/filters/<filter_id>', ('PUT',)),
    ('/api/equipment/fov-calculator', ('POST',)),
    ('/api/equipment/mounts', ('GET',)),
    ('/api/equipment/mounts', ('POST',)),
    ('/api/equipment/mounts/<mount_id>', ('DELETE',)),
    ('/api/equipment/mounts/<mount_id>', ('GET',)),
    ('/api/equipment/mounts/<mount_id>', ('PUT',)),
    ('/api/equipment/summary', ('GET',)),
    ('/api/equipment/telescopes', ('GET',)),
    ('/api/equipment/telescopes', ('POST',)),
    ('/api/equipment/telescopes/<telescope_id>', ('DELETE',)),
    ('/api/equipment/telescopes/<telescope_id>', ('GET',)),
    ('/api/equipment/telescopes/<telescope_id>', ('PUT',)),
    # --- connectors ---
    ('/api/connectors', ('GET',)),
    ('/api/connectors/<name>/config', ('POST',)),
    ('/api/connectors/allsky/health', ('GET',)),
    ('/api/connectors/allsky/health', ('POST',)),
    ('/api/connectors/allsky/proxy', ('GET',)),
    ('/api/connectors/allsky/status', ('GET',)),
    ('/api/connectors/allsky/urls', ('GET',)),
    ('/api/connectors/astrodex_stream/rotate', ('POST',)),
    ('/api/connectors/myastroshine/health', ('GET',)),
    ('/api/connectors/myastroshine/health', ('POST',)),
    ('/api/connectors/mqtt/health', ('GET',)),
    ('/api/connectors/mqtt/publish', ('POST',)),
    ('/api/connectors/mqtt/remove', ('POST',)),
    ('/api/connectors/mqtt/status', ('GET',)),
    # --- shared MQTT connections ---
    ('/api/mqtt-connections', ('GET',)),
    ('/api/mqtt-connections', ('POST',)),
    ('/api/mqtt-connections/<connection_id>', ('DELETE',)),
    ('/api/mqtt-connections/<connection_id>', ('PUT',)),
    ('/api/mqtt-connections/health', ('POST',)),
    # --- skytonight (blueprint) ---
    ('/api/catalogues', ('GET',)),
    ('/api/scheduler/status', ('GET',)),
    ('/api/scheduler/trigger', ('POST',)),
    ('/api/skytonight/alttime/<target_id>', ('GET',)),
    ('/api/skytonight/data/bodies', ('GET',)),
    ('/api/skytonight/data/comets', ('GET',)),
    ('/api/skytonight/data/dso', ('GET',)),
    ('/api/skytonight/data/transients', ('GET',)),
    ('/api/skytonight/transients/highlights', ('GET',)),
    ('/api/skytonight/moon-advice', ('GET',)),
    ('/api/exports/formats', ('GET',)),
    ('/api/plan-my-night/export/<format_key>', ('GET',)),
    ('/api/wishlist/export/<format_key>', ('GET',)),
    ('/api/skytonight/export/<format_key>', ('POST',)),
    ('/api/observation-sessions/<session_id>/entries/<entry_id>/export/<format_key>', ('GET',)),
    ('/api/astrodex/items/<item_id>/export/<format_key>', ('GET',)),
    ('/api/skytonight/dataset/rebuild', ('POST',)),
    ('/api/skytonight/dataset/status', ('GET',)),
    ('/api/skytonight/log', ('GET',)),
    ('/api/skytonight/logs/<catalogue>', ('GET',)),
    ('/api/skytonight/logs/<catalogue>/exists', ('GET',)),
    ('/api/skytonight/recommendations', ('GET',)),
    ('/api/skytonight/reports', ('GET',)),
    ('/api/skytonight/reports/<catalogue>', ('GET',)),
    ('/api/skytonight/scheduler/status', ('GET',)),
    ('/api/skytonight/scheduler/trigger', ('POST',)),
    ('/api/skytonight/skymap', ('GET',)),
    ('/api/skytonight/target-debug', ('GET',)),
    ('/api/skytonight/combination-recommendations', ('POST',)),
    ('/api/skytonight/visibility-calendar', ('GET',)),
    ('/api/skytonight/visibility-heatmap', ('GET',)),
    ('/api/skytonight/framing', ('GET',)),
    ('/api/skytonight/framing/image/<filename>', ('GET',)),
}


def _actual_routes(flask_app):
    routes = set()
    for rule in flask_app.url_map.iter_rules():
        methods = tuple(sorted(m for m in rule.methods if m not in ('HEAD', 'OPTIONS')))
        if methods:
            routes.add((rule.rule, methods))
    return routes


@pytest.mark.unit
def test_no_breaking_route_changes():
    """Fails if any route is added, removed, or changes its HTTP method.

    To update intentionally: edit EXPECTED_ROUTES and document the change
    in CHANGELOG.md (## [Unreleased]).
    """
    actual = _actual_routes(app)

    added = actual - EXPECTED_ROUTES
    removed = EXPECTED_ROUTES - actual

    messages = []
    if added:
        messages.append("Routes added (not in EXPECTED_ROUTES):\n" + "\n".join(f"  {p} {m}" for p, m in sorted(added)))
    if removed:
        messages.append("Routes removed (missing from app):\n" + "\n".join(f"  {p} {m}" for p, m in sorted(removed)))

    assert not added and not removed, "\n\n" + "\n\n".join(messages)
