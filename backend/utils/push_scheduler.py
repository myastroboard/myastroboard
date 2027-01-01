"""
Server-side push notification scheduler.

Runs every POLL_INTERVAL_SECONDS in a background thread.
Evaluates N1-N12 trigger conditions using cached data, then sends Web Push
to subscribed users whose notifications are enabled and cooldown has elapsed.

Cooldown is tracked in-memory (resets on server restart, acceptable for a
5-minute scheduler - the worst case is one duplicate notification per restart).

Multi-worker safety: a process-level lock file (push_scheduler.lock) ensures
only one Gunicorn worker runs the scheduler. The OS releases the lock
automatically when the worker process exits, letting another worker take over.
"""

import os
import sys
import threading
import time
from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from utils.instance_identity import notification_icon
from utils.logging_config import get_logger
from utils.push_manager import DeliveryRound

if sys.platform == 'win32':
    import msvcrt
else:  # pragma: no cover - import-time platform choice; the flock calls are tested
    import fcntl

logger = get_logger(__name__)

POLL_INTERVAL_SLOW = 5 * 60  # 5 min - default
POLL_INTERVAL_FAST = 60  # 1 min - during/near active observation sessions

# {user_id: {trigger_id: last_sent_epoch_seconds}}
_last_sent: dict[str, dict[str, float]] = {}
_lock = threading.Lock()

# {user_id: set_of_entry_ids} - prevents re-sending N2 for the same plan entry
_n2_notified: dict[str, set[Any]] = {}

# {(user_id, location key of N10): date of the night announced} - one message per night chosen
_n10_announced: dict[tuple[str, str], str] = {}

# {(user_id, location key of N11): {event: its moment}} - one message per event
_n11_announced: dict[tuple[str, str], dict[str, datetime]] = {}

# {user_id: ids of the objects N12 announced} - one message per object
_n12_announced: dict[str, set[str]] = {}

# True when any user has an active or near (≤30 min) observation session
_any_active_night: bool = False

# The deliveries of the current poll cycle
_round = DeliveryRound()

_scheduler_thread: threading.Thread | None = None
_stop_event = threading.Event()
_lock_file = None  # held open for the lifetime of the process that wins the lock


# ---------------------------------------------------------------------------
# Cooldown helpers
# ---------------------------------------------------------------------------


def _was_recently_notified(user_id: str, trigger_id: str, cooldown_s: float) -> bool:
    with _lock:
        last = _last_sent.get(user_id, {}).get(trigger_id)
    return last is not None and (time.monotonic() - last) < cooldown_s


def _mark_notified(user_id: str, trigger_id: str) -> None:
    with _lock:
        _last_sent.setdefault(user_id, {})[trigger_id] = time.monotonic()


# ---------------------------------------------------------------------------
# Push delivery
# ---------------------------------------------------------------------------


def _send(user: Any, trigger_id: str, title: str, body: str, url: str, ttl: int = 0, urgency: str = 'normal') -> bool:
    """Send push to all subscriptions of a user and mark as notified. True when a device received it.

    ttl:     seconds the push service keeps the message if the device is offline.
             Set to the trigger's lead time so offline devices still receive the
             alert when they come back within the relevant window.
    urgency: RFC 8030 urgency header. 'normal' (default) respects device Doze
             batching. Use 'high' only for very short windows (N3, N7) where
             immediate delivery matters and 'normal' might miss the event.
    """
    if not user.push_subscriptions:
        return False

    icon = notification_icon()
    badge = '/static/ico/android/launchericon-72x72.png'
    payload = {
        'title': title,
        'body': body,
        'icon': icon,
        'badge': badge,
        'tag': trigger_id,
        'data': {'url': url},
    }

    n_subs = len(user.push_subscriptions)
    logger.info(f"[{trigger_id}] Sending push to {user.username} ({n_subs} sub(s)): {title} - {body}")

    delivered, dead_endpoints = _round.send(user.user_id, user.push_subscriptions, payload, ttl, urgency)

    logger.info(f"[{trigger_id}] Delivered to {delivered}/{n_subs} subscription(s) for {user.username}")

    if dead_endpoints:
        _cleanup_dead_subscriptions(user, dead_endpoints)

    # Only record the cooldown when at least one device actually received the push.
    # If every subscription failed, skip marking so the next poll can retry: the push
    # service answers again, or the user re-subscribed (page-load auto-resubscription).
    if delivered > 0:
        _mark_notified(user.user_id, trigger_id)
    return delivered > 0


def _cleanup_dead_subscriptions(user: Any, endpoints: list[Any]) -> None:
    """Remove expired/invalid push subscriptions from the user."""
    try:
        from utils.auth import user_manager

        def _drop(stored: Any) -> None:
            stored.push_subscriptions = [s for s in stored.push_subscriptions if s.get('endpoint') not in endpoints]

        # `user` was read at the start of this poll; applying the change to a fresh copy under
        # the users.json write lock keeps it from reverting another worker's save made meanwhile.
        user_manager.modify_user(user.user_id, _drop)
        _drop(user)
    except Exception as e:
        logger.warning(f"Failed to clean dead subscriptions for {user.username}: {e}")


# ---------------------------------------------------------------------------
# Trigger evaluation (per-user)
# ---------------------------------------------------------------------------


def _get_notif_prefs(user: Any) -> dict[str, Any]:
    """Extract notification trigger config from user preferences."""
    return user.preferences.get('notifications', {}).get('triggers', {})


def _get_muted_location_ids(user: Any) -> set[Any]:
    """Per-location mute list (v1.2): locations the user opted out of notifications for."""
    raw = user.preferences.get('notifications', {}).get('disabled_location_ids', [])
    return {lid for lid in raw if isinstance(lid, str)} if isinstance(raw, list) else set()


def _t(user: Any, key: str, **params: Any) -> str:
    """Translate a push notification string using the user's preferred language."""
    from utils.i18n_utils import get_translated_message

    lang = user.preferences.get('language', 'en')
    return get_translated_message(f'settings.{key}', language=lang, **params)


def _with_location(user: Any, body: str, location_name: str | None, multi_location: bool | None) -> str:
    """Append the location name to a push body - only for multi-location users.

    Single-location installs (the vast majority) keep messages exactly as they
    read pre-v1.2: no location noise.
    """
    if not multi_location or not location_name:
        return body
    return _t(user, 'push_location_suffix', body=body, location_name=location_name)


def _loc_trigger_key(trigger_id: str, location_id: str | None) -> str:
    """Cooldown key per (trigger, location) so two watched locations don't suppress each other."""
    return f'{trigger_id}@{location_id}' if location_id else trigger_id


def _check_n7_aurora(user: Any, cache_data: dict[str, Any] | None, loc: dict[str, Any] | None = None) -> None:
    if not cache_data:
        logger.debug(f"N7 skip {user.username}: no aurora cache")
        return
    triggers = _get_notif_prefs(user)
    t = triggers.get('N7', {})
    if not t.get('enabled', True):
        logger.debug(f"N7 skip {user.username}: trigger disabled")
        return

    loc = loc or {}
    trigger_key = _loc_trigger_key('N7', loc.get('id'))

    kp = cache_data.get('current', {}).get('kp_index')
    if not isinstance(kp, (int, float)):
        logger.debug(f"N7 skip {user.username}: kp_index missing or non-numeric ({kp!r})")
        return
    threshold = t.get('kp_threshold', 5)
    if kp < threshold:
        logger.debug(f"N7 skip {user.username}: kp={kp:.1f} below threshold={threshold}")
        return
    if _was_recently_notified(user.user_id, trigger_key, 4 * 60 * 60):
        logger.debug(f"N7 skip {user.username}: cooldown active")
        return

    visibility_raw = cache_data.get('current', {}).get('visibility_level', '')
    vis_key = f'push_kp_visibility_{visibility_raw.lower().replace(" ", "_")}'
    translated_vis = _t(user, vis_key)
    visibility = visibility_raw if translated_vis.startswith('settings.') else translated_vis
    _send(
        user,
        trigger_key,
        _t(user, 'push_n7_title'),
        _with_location(
            user, _t(user, 'push_n7_body', kp=f'{kp:.1f}', visibility=visibility), loc.get('name'), loc.get('multi')
        ),
        '/#forecast-astro/aurora',
        ttl=3600,
        urgency='high',
    )  # aurora: immediate delivery, can last ~1 h


def _check_n1_plan_start(user: Any, plan_payload: dict[str, Any] | None, multi_location: bool = False) -> None:
    if not plan_payload or plan_payload.get('state') == 'none':
        logger.debug(f"N1 skip {user.username}: no active plan")
        return
    triggers = _get_notif_prefs(user)
    t = triggers.get('N1', {})
    if not t.get('enabled', True):
        logger.debug(f"N1 skip {user.username}: trigger disabled")
        return
    if plan_payload.get('timeline', {}).get('is_inside_night'):
        logger.debug(f"N1 skip {user.username}: session already started")
        return

    plan = plan_payload.get('plan') or {}
    night_start_str = plan.get('night_start')
    if not night_start_str:
        logger.debug(f"N1 skip {user.username}: no night_start in plan")
        return

    try:
        night_start = datetime.fromisoformat(night_start_str)
        if night_start.tzinfo is None:
            night_start = night_start.replace(tzinfo=UTC)
        now = datetime.now(UTC)
        ms_until = (night_start - now).total_seconds()
        lead_s = t.get('lead_minutes', 15) * 60
        logger.debug(f"N1 {user.username}: night_start in {ms_until:.0f}s, lead={lead_s}s")
        if 0 < ms_until <= lead_s and not _was_recently_notified(user.user_id, 'N1', 2 * 60 * 60):
            minutes = round(ms_until / 60)
            _send(
                user,
                'N1',
                _t(user, 'push_n1_title'),
                _with_location(
                    user,
                    _t(user, 'push_n1_body', minutes=minutes),
                    plan.get('location_name'),
                    bool(multi_location),
                ),
                '/#skytonight/plan-my-night',
                ttl=int(ms_until),
            )
    except Exception as e:
        logger.debug(f"N1 check error for {user.username}: {e}")


def _check_n2_next_target(user: Any, plan_payload: dict[str, Any] | None, multi_location: bool = False) -> None:
    if not plan_payload or plan_payload.get('state') == 'none':
        logger.debug(f"N2 skip {user.username}: no active plan")
        return
    if not plan_payload.get('timeline', {}).get('is_inside_night'):
        logger.debug(f"N2 skip {user.username}: not inside night window")
        return
    triggers = _get_notif_prefs(user)
    t = triggers.get('N2', {})
    if not t.get('enabled', True):
        logger.debug(f"N2 skip {user.username}: trigger disabled")
        return

    entries = (plan_payload.get('plan') or {}).get('entries', [])
    lead_s = t.get('lead_minutes', 5) * 60
    now = datetime.now(UTC)

    notified_set = _n2_notified.setdefault(user.user_id, set())

    notified = False
    for entry in entries:
        if entry.get('done'):
            continue
        start_str = entry.get('timeline_start')
        if not start_str:
            continue
        try:
            start = datetime.fromisoformat(start_str)
            if start.tzinfo is None:
                start = start.replace(tzinfo=UTC)
            ms_until = (start - now).total_seconds()
            if ms_until <= 0:
                continue
            if ms_until > lead_s:
                logger.debug(f"N2 skip {user.username}: next undone target in {ms_until:.0f}s, outside lead={lead_s}s")
                notified = True  # treated as handled - suppress the fallthrough log
                break  # entries are chronological

            entry_id = entry.get('id') or entry.get('target_name') or entry.get('name', '?')
            if entry_id in notified_set:
                logger.debug(f"N2 skip {user.username}: already notified for {entry_id!r}")
                notified = True
                break
            notified_set.add(entry_id)
            minutes = round(ms_until / 60)
            name = entry.get('name') or entry.get('target_name', '?')
            _send(
                user,
                'N2',
                _t(user, 'push_n2_title'),
                _with_location(
                    user,
                    _t(user, 'push_n2_body', name=name, minutes=minutes),
                    (plan_payload.get('plan') or {}).get('location_name'),
                    bool(multi_location),
                ),
                '/#skytonight/plan-my-night',
                ttl=int(ms_until),
            )
            notified = True
            break
        except Exception as e:
            logger.debug(f"N2 entry check error for {user.username}: {e}")
    if not notified:
        logger.debug(f"N2 skip {user.username}: no undone targets with a future start time")


def _check_n6_darkness(user: Any, cache_data: dict[str, Any] | None, loc: dict[str, Any] | None = None) -> None:
    if not cache_data:
        logger.debug(f"N6 skip {user.username}: no sun_report cache")
        return
    triggers = _get_notif_prefs(user)
    t = triggers.get('N6', {})
    if not t.get('enabled', True):
        logger.debug(f"N6 skip {user.username}: trigger disabled")
        return

    loc = loc or {}
    trigger_key = _loc_trigger_key('N6', loc.get('id'))

    # Use the pre-computed UTC field to avoid timezone and cache-reset bugs.
    # (astronomical_dusk in sun.* is naive local time and the cache can refresh
    # after midnight UTC - before local dusk passes - resetting the countdown.)
    dusk_str = cache_data.get('next_astronomical_dusk_utc')
    if not dusk_str:
        logger.debug(f"N6 skip {user.username}: no next_astronomical_dusk_utc in cache")
        return
    try:
        dusk = datetime.fromisoformat(dusk_str)
        if dusk.tzinfo is None:
            dusk = dusk.replace(tzinfo=UTC)
        now = datetime.now(UTC)
        ms_until = (dusk - now).total_seconds()
        lead_s = t.get('lead_minutes', 20) * 60
        logger.debug(f"N6 {user.username}: dusk in {ms_until:.0f}s, lead={lead_s}s")
        if 0 < ms_until <= lead_s and not _was_recently_notified(user.user_id, trigger_key, 8 * 60 * 60):
            minutes = round(ms_until / 60)
            try:
                tz_name = cache_data.get('location', {}).get('timezone', 'UTC')
                dusk_local_time = dusk.astimezone(ZoneInfo(tz_name)).strftime('%H:%M')
            except Exception:
                dusk_local_time = ''
            _send(
                user,
                trigger_key,
                _t(user, 'push_n6_title'),
                _with_location(
                    user,
                    _t(user, 'push_n6_body', minutes=minutes, time=dusk_local_time),
                    loc.get('name'),
                    loc.get('multi'),
                ),
                '/#forecast-astro/astro-weather',
                ttl=int(ms_until),
            )
    except Exception as e:
        logger.debug(f"N6 check error for {user.username}: {e}")


def _check_n3_iss(user: Any, cache_data: dict[str, Any] | None, loc: dict[str, Any] | None = None) -> None:
    if not cache_data:
        logger.debug(f"N3 skip {user.username}: no iss_passes cache")
        return
    triggers = _get_notif_prefs(user)
    t = triggers.get('N3', {})
    if not t.get('enabled', True):
        logger.debug(f"N3 skip {user.username}: trigger disabled")
        return

    loc = loc or {}
    lead_s = t.get('lead_minutes', 10) * 60
    now = datetime.now(UTC)

    candidates = []
    for transit in cache_data.get('solar_transits', []):
        start_str = transit.get('start_time')
        if start_str:
            try:
                dt = datetime.fromisoformat(start_str)
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=UTC)
                if dt > now:
                    candidates.append((dt, 'solar'))
            except Exception as e:
                logger.debug(f"N3 {user.username}: bad solar transit timestamp {start_str!r}: {e}")
    for transit in cache_data.get('lunar_transits', []):
        start_str = transit.get('start_time')
        if start_str:
            try:
                dt = datetime.fromisoformat(start_str)
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=UTC)
                if dt > now:
                    candidates.append((dt, 'lunar'))
            except Exception as e:
                logger.debug(f"N3 {user.username}: bad lunar transit timestamp {start_str!r}: {e}")

    if not candidates:
        logger.debug(f"N3 skip {user.username}: no upcoming ISS transits")
        return
    candidates.sort(key=lambda x: x[0])
    next_dt, transit_type = candidates[0]
    ms_until = (next_dt - now).total_seconds()
    logger.debug(f"N3 {user.username}: next {transit_type} transit in {ms_until:.0f}s, lead={lead_s}s")
    if ms_until > lead_s:
        return
    trigger_key = _loc_trigger_key('N3', loc.get('id'))
    if _was_recently_notified(user.user_id, trigger_key, 60 * 60):
        logger.debug(f"N3 skip {user.username}: cooldown active")
        return

    minutes = round(ms_until / 60)
    body_key = 'push_n3_solar_body' if transit_type == 'solar' else 'push_n3_lunar_body'
    _send(
        user,
        trigger_key,
        _t(user, 'push_n3_title'),
        _with_location(user, _t(user, body_key, minutes=minutes), loc.get('name'), loc.get('multi')),
        '/#spaceflight/orbital-stations',
        ttl=int(ms_until),
        urgency='high',
    )  # short window (≤10 min): needs immediate delivery


def _check_n8_css(user: Any, cache_data: dict[str, Any] | None, loc: dict[str, Any] | None = None) -> None:
    if not cache_data:
        logger.debug(f"N8 skip {user.username}: no css_passes cache")
        return
    triggers = _get_notif_prefs(user)
    t = triggers.get('N8', {})
    if not t.get('enabled', True):
        logger.debug(f"N8 skip {user.username}: trigger disabled")
        return

    loc = loc or {}
    lead_s = t.get('lead_minutes', 10) * 60
    now = datetime.now(UTC)

    candidates = []
    for transit in cache_data.get('solar_transits', []):
        start_str = transit.get('start_time')
        if start_str:
            try:
                dt = datetime.fromisoformat(start_str)
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=UTC)
                if dt > now:
                    candidates.append((dt, 'solar'))
            except Exception as e:
                logger.debug(f"N8 {user.username}: bad solar transit timestamp {start_str!r}: {e}")
    for transit in cache_data.get('lunar_transits', []):
        start_str = transit.get('start_time')
        if start_str:
            try:
                dt = datetime.fromisoformat(start_str)
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=UTC)
                if dt > now:
                    candidates.append((dt, 'lunar'))
            except Exception as e:
                logger.debug(f"N8 {user.username}: bad lunar transit timestamp {start_str!r}: {e}")

    if not candidates:
        logger.debug(f"N8 skip {user.username}: no upcoming CSS transits")
        return
    candidates.sort(key=lambda x: x[0])
    next_dt, transit_type = candidates[0]
    ms_until = (next_dt - now).total_seconds()
    logger.debug(f"N8 {user.username}: next {transit_type} transit in {ms_until:.0f}s, lead={lead_s}s")
    if ms_until > lead_s:
        return
    trigger_key = _loc_trigger_key('N8', loc.get('id'))
    if _was_recently_notified(user.user_id, trigger_key, 60 * 60):
        logger.debug(f"N8 skip {user.username}: cooldown active")
        return

    minutes = round(ms_until / 60)
    body_key = 'push_n8_solar_body' if transit_type == 'solar' else 'push_n8_lunar_body'
    _send(
        user,
        trigger_key,
        _t(user, 'push_n8_title'),
        _with_location(user, _t(user, body_key, minutes=minutes), loc.get('name'), loc.get('multi')),
        '/#spaceflight/orbital-stations',
        ttl=int(ms_until),
        urgency='high',
    )  # short window (≤10 min): needs immediate delivery


def _check_n4_n5_eclipse(
    user: Any, solar_data: dict[str, Any] | None, lunar_data: dict[str, Any] | None, loc: dict[str, Any] | None = None
) -> None:
    triggers = _get_notif_prefs(user)
    now = datetime.now(UTC)
    loc = loc or {}

    # payload_key is the one the eclipse cache jobs actually write (update_solar_eclipse_cache /
    # update_lunar_eclipse_cache) - the payload is nested, not at the root of the cache entry.
    for trigger_id, cache_data, payload_key, title_key, body_key, url in (
        ('N4', lunar_data, 'lunar_eclipse', 'push_n4_title', 'push_n4_body', '/#forecast-astro/moon'),
        ('N5', solar_data, 'solar_eclipse', 'push_n5_title', 'push_n5_body', '/#forecast-astro/sun'),
    ):
        t = triggers.get(trigger_id, {})
        if not t.get('enabled', True):
            logger.debug(f"{trigger_id} skip {user.username}: trigger disabled")
            continue
        if not cache_data:
            logger.debug(f"{trigger_id} skip {user.username}: no cache data")
            continue

        peak_str = (cache_data.get(payload_key) or {}).get('peak_time')
        if not peak_str:
            logger.debug(f"{trigger_id} skip {user.username}: no peak_time in cache")
            continue
        try:
            peak = datetime.fromisoformat(peak_str)
            if peak.tzinfo is None:
                peak = peak.replace(tzinfo=UTC)
            ms_until = (peak - now).total_seconds()
            lead_s = t.get('lead_minutes', 30) * 60
            logger.debug(f"{trigger_id} {user.username}: peak in {ms_until:.0f}s, lead={lead_s}s")
            trigger_key = _loc_trigger_key(trigger_id, loc.get('id'))
            if 0 < ms_until <= lead_s and not _was_recently_notified(user.user_id, trigger_key, 4 * 60 * 60):
                minutes = round(ms_until / 60)
                _send(
                    user,
                    trigger_key,
                    _t(user, title_key),
                    _with_location(user, _t(user, body_key, minutes=minutes), loc.get('name'), loc.get('multi')),
                    url,
                    ttl=int(ms_until),
                )
        except Exception as e:
            logger.debug(f"{trigger_id} check error for {user.username}: {e}")


# Windows shorter than this are effectively instantaneous events (eclipses, transits...)
# and are handled by their own dedicated triggers instead of N9.
_N9_MIN_WINDOW_SECONDS = 36 * 60 * 60


def _n9_event_title(user: Any, event: dict[str, Any]) -> str:
    """Rebuild a solar-system-event title in the user's own language.

    The solar_system_events cache is built once by a background job with no
    per-user locale (update_solar_system_events_cache never passes `language`,
    so SolarSystemEventsService defaults to English) - the cached 'title' is
    therefore always English. Re-derive it from the raw event data using the
    same i18n keys the cache-building service used, so the push body doesn't
    splice an English title into a sentence translated for the user.
    """
    from utils.i18n_utils import get_translated_message

    lang = user.preferences.get('language', 'en')
    raw = event.get('raw_data') or {}
    event_type = event.get('event_type')
    try:
        if event_type == 'Meteor Shower' and raw.get('shower'):
            return get_translated_message(
                'events_api.solar_system.meteor_shower_title', language=lang, shower_name=raw['shower']
            )
        if event_type == 'Comet Appearance' and raw.get('comet'):
            return get_translated_message('events_api.solar_system.comet_title', language=lang, comet_name=raw['comet'])
    except Exception as exc:
        logger.debug(f'N9 title translation fallback for event_type={event_type!r}: {exc}')
    return event.get('title') or 'Solar system event'


def _n9_days_until(peak: datetime, now: datetime, tz_name: str | None) -> int:
    """Whole calendar days between now and `peak`, in the observing site's own timezone.

    Rounding the raw duration would call a peak 11 hours out "0 days" - not a sentence in
    any of our languages - and would call it "today" even when it actually lands after
    local midnight. Comparing local dates instead gives the same day granularity the
    calendar UI already shows (EventsAggregator.days_until_event): 0 is today, 1 tomorrow.
    """
    tz: Any = UTC
    if tz_name:
        try:
            tz = ZoneInfo(tz_name)
        except Exception:
            logger.debug(f"N9: unknown timezone {tz_name!r}, falling back to UTC")
    return (peak.astimezone(tz).date() - now.astimezone(tz).date()).days


def _check_n9_solsys_window(user: Any, cache_data: dict[str, Any] | None, loc: dict[str, Any] | None = None) -> None:
    """N9 - heads-up ahead of a multi-day solar-system event's peak (meteor shower, comet
    visibility window...). Unlike eclipses/transits, these events carry a start_time..end_time
    span around peak_time rather than being a single instant, but the trigger still follows the
    same 'notify N before peak' shape as every other trigger - just in days instead of minutes,
    via the same lead_minutes preference field (stored as day-equivalent minutes).
    """
    if not cache_data:
        logger.debug(f"N9 skip {user.username}: no solar_system_events cache")
        return
    triggers = _get_notif_prefs(user)
    t = triggers.get('N9', {})
    if not t.get('enabled', True):
        logger.debug(f"N9 skip {user.username}: trigger disabled")
        return

    loc = loc or {}
    now = datetime.now(UTC)
    lead_s = t.get('lead_minutes', 2880) * 60
    tz_name = (cache_data.get('location') or {}).get('timezone')

    for event in cache_data.get('events', []):
        start_str = event.get('start_time')
        end_str = event.get('end_time')
        peak_str = event.get('peak_time')
        if not start_str or not end_str or not peak_str:
            continue
        try:
            start = datetime.fromisoformat(start_str)
            end = datetime.fromisoformat(end_str)
            peak = datetime.fromisoformat(peak_str)
            if start.tzinfo is None:
                start = start.replace(tzinfo=UTC)
            if end.tzinfo is None:
                end = end.replace(tzinfo=UTC)
            if peak.tzinfo is None:
                peak = peak.replace(tzinfo=UTC)
        except Exception as e:
            logger.debug(f"N9 {user.username}: bad window timestamps: {e}")
            continue

        if (end - start).total_seconds() <= _N9_MIN_WINDOW_SECONDS:
            continue  # effectively instantaneous, not a multi-day window - own trigger handles it

        ms_until = (peak - now).total_seconds()
        logger.debug(f"N9 {user.username}: peak in {ms_until:.0f}s, lead={lead_s}s")
        if ms_until <= 0 or ms_until > lead_s:
            continue

        trigger_key = _loc_trigger_key('N9', loc.get('id'))
        if _was_recently_notified(user.user_id, trigger_key, 20 * 60 * 60):
            logger.debug(f"N9 skip {user.username}: cooldown active")
            continue

        title = _n9_event_title(user, event)
        days = _n9_days_until(peak, now, tz_name)
        if days <= 0:
            body = _t(user, 'push_n9_body_today', title=title)
        elif days == 1:
            body = _t(user, 'push_n9_body_tomorrow', title=title)
        else:
            body = _t(user, 'push_n9_body', title=title, days=days)
        _send(
            user,
            trigger_key,
            _t(user, 'push_n9_title'),
            _with_location(user, body, loc.get('name'), loc.get('multi')),
            '/#forecast-astro/calendar',
            ttl=int(ms_until),
        )
        break  # one solar-system-window push per poll cycle


# Hours of the observing site between which N10 may be sent: planning news, never worth waking someone
_N10_FIRST_HOUR = 9
_N10_LAST_HOUR = 21
_WEEKDAYS = ('monday', 'tuesday', 'wednesday', 'thursday', 'friday', 'saturday', 'sunday')


def _n10_night_name(night: date, today: date, language: str) -> str:
    """Name of a night of the week ahead in the user's language: tonight, tomorrow night, Thursday night."""
    from utils.i18n_utils import get_translated_message

    days = (night - today).days
    key = {0: 'tonight', 1: 'tomorrow'}.get(days, _WEEKDAYS[night.weekday()])
    return get_translated_message(f'week_outlook.night_names.{key}', language=language)


def _check_n10_best_night(user: Any, cache_data: dict[str, Any] | None, loc: dict[str, Any] | None = None) -> None:
    """N10 - the best night of the week ahead, off until the user turns it on.

    The forecast is renewed every few hours and the best night moves with it. An announced night
    therefore stands until it is over or no longer good: only then is another one announced.
    """
    if not _get_notif_prefs(user).get('N10', {}).get('enabled', False):
        logger.debug(f"N10 skip {user.username}: trigger disabled")
        return

    from weather.week_outlook import current_outlook  # lazy: pandas, only needed once the trigger is on

    now = datetime.now(UTC)
    outlook = current_outlook(cache_data, now)
    if not outlook:
        logger.debug(f"N10 skip {user.username}: no week_outlook cache")
        return
    local_now = now.astimezone(ZoneInfo(outlook['timezone']))
    if not _N10_FIRST_HOUR <= local_now.hour < _N10_LAST_HOUR:
        return

    loc = loc or {}
    trigger_key = _loc_trigger_key('N10', loc.get('id'))
    nights = {night['date']: night for night in outlook['nights']}
    announced = nights.get(_n10_announced.get((user.user_id, trigger_key), ''))
    if announced and announced['good']:
        logger.debug(f"N10 skip {user.username}: the night of {announced['date']} is already announced")
        return
    best = nights.get(outlook['best_date'] or '')
    if not best or _was_recently_notified(user.user_id, trigger_key, 20 * 60 * 60):
        logger.debug(f"N10 skip {user.username}: no good night ahead, or cooldown active")
        return

    language = user.preferences.get('language', 'en')
    body = _t(
        user,
        'push_n10_body' if best['confidence'] == 'forecast' else 'push_n10_body_trend',
        night=_n10_night_name(date.fromisoformat(best['date']), local_now.date(), language),
        score=f"{best['score']:.1f}",
        hours=f"{best['moonless_hours']:.1f}",
    )
    sent = _send(
        user,
        trigger_key,
        _t(user, 'push_n10_title'),
        _with_location(user, body, loc.get('name'), loc.get('multi')),
        '/#forecast-astro/astro-weather',
        ttl=12 * 60 * 60,
    )
    if sent:
        _n10_announced[(user.user_id, trigger_key)] = best['date']


_N11_DEFAULT_LEAD_MINUTES = 720
# Event type -> key of its title and the placeholders of that title, by field of the raw data
_N11_TITLES: dict[str, tuple[str, dict[str, str]]] = {
    'Moon Conjunction': ('events_api.planetary.moon_conjunction_title', {'planet': 'planet2'}),
    'Planetary Conjunction': (
        'events_api.planetary.conjunction_title',
        {'planet1': 'planet1', 'planet2': 'planet2'},
    ),
    'Lunar Occultation': ('events_api.planetary.occultation_title', {'planet': 'planet2'}),
    'Lunar X': ('events_api.special_phenomena.lunar_x_title', {}),
}


def _n11_event_title(user: Any, event: dict[str, Any]) -> str:
    """Title of the event in the user's language: the caches are written in English."""
    from utils.i18n_utils import get_translated_message

    language = user.preferences.get('language', 'en')
    title_key, fields = _N11_TITLES[event['event_type']]
    raw = event.get('raw_data') or {}
    names = {}
    for placeholder, field in fields.items():
        name = str(raw.get(field) or '')
        key = f'planets.{name.lower()}'
        translated = get_translated_message(key, language=language)
        names[placeholder] = name if translated == key else translated  # a star keeps its own name
    return get_translated_message(title_key, language=language, **names)


def _n11_moment(event: dict[str, Any]) -> tuple[datetime, float] | None:
    """When to look at a remarkable event and how high it then stands; None when that is not known."""
    raw = event.get('raw_data') or {}
    when, height = event.get('best_time') or event.get('peak_time'), event.get('best_altitude_degrees')
    for contact in (event.get('contacts') or {}).values():
        if contact.get('time') == when:
            height = contact.get('altitude_degrees')
    if height is None:
        height = raw.get('best_moon_altitude_deg')
    try:
        return datetime.fromisoformat(str(when)).astimezone(UTC), float(str(height))
    except ValueError:
        return None


def _check_n11_remarkable(
    user: Any, caches: list[dict[str, Any] | None], tz_name: str | None, loc: dict[str, Any] | None = None
) -> None:
    """N11 - a remarkable event the location can see: a close conjunction, a planet or a bright star
    hidden by the Moon, the Lunar X and V. Off until the user turns it on; each event is sent once.

    ``caches`` are the planetary_events and special_phenomena ones, whose events say ``remarkable``.
    """
    trigger = _get_notif_prefs(user).get('N11', {})
    if not trigger.get('enabled', False):
        logger.debug(f"N11 skip {user.username}: trigger disabled")
        return

    loc = loc or {}
    now = datetime.now(UTC)
    lead_s = trigger.get('lead_minutes', _N11_DEFAULT_LEAD_MINUTES) * 60
    trigger_key = _loc_trigger_key('N11', loc.get('id'))
    announced = _n11_announced.setdefault((user.user_id, trigger_key), {})
    timezone = ZoneInfo(tz_name) if tz_name else UTC

    for event in [event for cache in caches for event in (cache or {}).get('events') or []]:
        if event.get('remarkable') is not True or event.get('event_type') not in _N11_TITLES:
            continue
        moment = _n11_moment(event)
        if moment is None:
            continue
        when, height = moment
        seconds = (when - now).total_seconds()
        title = _n11_event_title(user, event)
        event_id = f'{event["event_type"]} {event.get("title")}'
        known = announced.get(event_id)
        # A new calculation may move the moment by a few minutes: still the same event
        if not 0 < seconds <= lead_s or (known and abs((when - known).total_seconds()) < 86400):
            continue
        minutes = round(seconds / 60)
        body = _t(
            user,
            'push_n11_body' if minutes >= 90 else 'push_n11_body_soon',
            title=title,
            time=when.astimezone(timezone).strftime('%H:%M'),
            hours=round(seconds / 3600),
            minutes=minutes,
            altitude=round(height),
        )
        sent = _send(
            user,
            trigger_key,
            _t(user, 'push_n11_title'),
            _with_location(user, body, loc.get('name'), loc.get('multi')),
            '/#forecast-astro/calendar',
            ttl=int(seconds),
        )
        if sent:
            announced[event_id] = when
        break  # one per poll cycle: the next one goes out a few minutes later


_N12_DEFAULT_MAGNITUDE_LIMIT = 13
# How long a supernova or a nova is news, once it has been announced or identified
_N12_NEWS = timedelta(days=3)


def _check_n12_new_object(user: Any, locations: list[dict[str, Any]], multi: bool) -> None:
    """N12 - a new supernova or nova observable tonight, off until the user turns it on.

    Bright enough when it was found for the limit the user chose, or close enough to become so. Sent
    once per object, for the first of the user's locations that can see it, and by day like N10.
    """
    trigger = _get_notif_prefs(user).get('N12', {})
    if not trigger.get('enabled', False):
        logger.debug(f"N12 skip {user.username}: trigger disabled")
        return

    from skytonight import transients_tonight  # lazy: astropy, only needed once the trigger is on

    now = datetime.now(UTC)
    limit = trigger.get('magnitude_limit', _N12_DEFAULT_MAGNITUDE_LIMIT)
    announced = _n12_announced.setdefault(user.user_id, set())
    for location in locations:
        timezone = ZoneInfo(location.get('timezone') or 'UTC')
        if not _N10_FIRST_HOUR <= now.astimezone(timezone).hour < _N10_LAST_HOUR:
            continue
        for item in transients_tonight.tonight(location, now)['objects']:
            if (
                item['id'] in announced
                or not item['observable']
                or not transients_tonight.is_remarkable(item, limit)
                or now - datetime.fromisoformat(item['news_at']) > _N12_NEWS
            ):
                continue
            faint = item['magnitude'] > limit
            body = _t(
                user,
                'push_n12_body_nearby' if faint else 'push_n12_body',
                name=f"{item['name']} ({item['galaxy']})" if item['galaxy'] else item['name'],
                magnitude=f"{item['magnitude']:.1f}",
                altitude=item['max_altitude'],
                time=datetime.fromisoformat(item['best_time']).strftime('%H:%M'),
            )
            sent = _send(
                user,
                f"N12:{item['id']}",
                _t(user, f"push_n12_title_{item['kind']}"),
                _with_location(user, body, location.get('name'), multi),
                '/#skytonight/skytonight-transients',
                ttl=12 * 60 * 60,
            )
            if sent:
                announced.add(item['id'])
            return  # one per poll cycle: the next one goes out a few minutes later


# ---------------------------------------------------------------------------
# Main poll loop
# ---------------------------------------------------------------------------


def _load_cache(key: str) -> dict[str, Any] | None:
    try:
        from cache.cache_store import load_shared_cache_entry

        entry = load_shared_cache_entry(key)
        return entry['data'] if entry else None
    except Exception:
        return None


def _pick_active_plan(user_id: str, username: str) -> dict[str, Any] | None:
    """The user's live plan, if any - see observation.plan_my_night.pick_active_plan."""
    try:
        from observation.plan_my_night import pick_active_plan
    except Exception as e:
        logger.debug(f"Could not import plan_my_night for {username}: {e}")
        return None
    return pick_active_plan(user_id, username)


def _wants_push(user: Any) -> bool:
    """Whether the user has notifications turned on and at least one device to send them to."""
    if not user.preferences.get('notifications', {}).get('enabled', True):
        logger.debug(f"Skipping {user.username}: notifications disabled")
        return False
    if not user.push_subscriptions:
        logger.debug(f"Skipping {user.username}: no push subscriptions")
        return False
    return True


def _is_night_near(plan_payload: dict[str, Any] | None) -> bool:
    """Whether the plan's night is running or starts within 30 minutes (fast polling)."""
    if not plan_payload or plan_payload.get('state') == 'none':
        return False
    if plan_payload.get('timeline', {}).get('is_inside_night'):
        return True
    night_start_str = (plan_payload.get('plan') or {}).get('night_start')
    if not night_start_str:
        return False
    try:
        night_start = datetime.fromisoformat(night_start_str)
        if night_start.tzinfo is None:
            night_start = night_start.replace(tzinfo=UTC)
        return 0 < (night_start - datetime.now(UTC)).total_seconds() < 30 * 60
    except Exception:
        return False  # malformed night_start timestamp


def _poll_user(user: Any, locations: list[Any], caches_for: Callable[[str], dict[str, dict[str, Any] | None]]) -> bool:
    """Evaluate every trigger for one user; True when their night is running or about to start."""
    logger.debug(f"Evaluating {user.username}: {len(user.push_subscriptions)} subscription(s)")

    # Locations this user watches: attributed set minus per-location mutes
    muted = _get_muted_location_ids(user)
    watched = [loc for loc in locations if loc.get('id') and loc['id'] not in muted]
    multi_location = len(watched) > 1

    # Plan data is per-user - pick the most active plan across all
    # combination-specific plan files (not just the default one).
    plan_payload = _pick_active_plan(user.user_id, user.username)

    _check_n1_plan_start(user, plan_payload, multi_location)
    _check_n2_next_target(user, plan_payload, multi_location)

    for location in watched:
        caches = caches_for(location['id'])
        loc_ctx = {'id': location['id'], 'name': location.get('name'), 'multi': multi_location}
        _check_n7_aurora(user, caches['aurora'], loc_ctx)
        _check_n6_darkness(user, caches['sun_report'], loc_ctx)
        _check_n3_iss(user, caches['iss_passes'], loc_ctx)
        _check_n8_css(user, caches['css_passes'], loc_ctx)
        _check_n4_n5_eclipse(user, caches['solar_eclipse'], caches['lunar_eclipse'], loc_ctx)
        _check_n9_solsys_window(user, caches['solar_system_events'], loc_ctx)
        _check_n10_best_night(user, caches['week_outlook'], loc_ctx)
        _check_n11_remarkable(
            user, [caches['planetary_events'], caches['special_phenomena']], location.get('timezone'), loc_ctx
        )
    _check_n12_new_object(user, watched, multi_location)

    return _is_night_near(plan_payload)


def _poll() -> None:
    """Single poll cycle: evaluate all triggers for all users.

    Multi-location (v1.2): location-scoped triggers (N3-N11; N12 once per object) run once per
    (user, attributed location) pair - minus locations the user muted via
    preferences.notifications.disabled_location_ids. Per-location caches are
    preloaded once per cycle. Plan triggers (N1/N2) stay per-plan (the plan is
    pinned to its own location).
    """
    global _any_active_night, _round
    any_active = False
    _round = DeliveryRound()

    try:
        from utils.auth import user_manager
        from utils.repo_config import get_locations_for_user, load_config

        config = load_config()

        # Preload per-location caches once per cycle: {location_id: {name: data}}
        _LOCATION_CACHE_NAMES = (
            'aurora',
            'sun_report',
            'iss_passes',
            'css_passes',
            'solar_eclipse',
            'lunar_eclipse',
            'solar_system_events',
            'week_outlook',
            'planetary_events',
            'special_phenomena',
        )
        location_caches: dict[str, dict[str, dict[str, Any] | None]] = {}

        def _caches_for(location_id: str) -> dict[str, dict[str, Any] | None]:
            if location_id not in location_caches:
                location_caches[location_id] = {
                    name: _load_cache(f'{name}:{location_id}') for name in _LOCATION_CACHE_NAMES
                }
            return location_caches[location_id]

        user_manager._reload_users_if_changed()
        # A copy: an account may be added or deleted by a request during the cycle
        users = list(user_manager.users.values())
        logger.debug(f"Poll cycle: {len(users)} user(s) loaded")
        for user in users:
            # One account whose data cannot be read costs its own alerts only, not everybody's
            try:
                if _wants_push(user) and _poll_user(user, get_locations_for_user(config, user), _caches_for):
                    any_active = True
            except Exception as e:
                logger.error(f"Push notification check failed for {user.username}: {e}")

    except Exception as e:
        logger.error(f"Push scheduler poll error: {e}")
    finally:
        _any_active_night = any_active


def _run() -> None:
    logger.info("Push notification scheduler started")
    while not _stop_event.is_set():
        _poll()
        delay = POLL_INTERVAL_FAST if _any_active_night else POLL_INTERVAL_SLOW
        _stop_event.wait(delay)
    logger.info("Push notification scheduler stopped")


# ---------------------------------------------------------------------------
# Public interface
# ---------------------------------------------------------------------------


def _acquire_lock() -> bool:
    """Try to acquire the push_scheduler lock file (non-blocking).

    Returns True if this process now owns the scheduler lock.
    The lock is held by keeping the file open; the OS releases it when the
    process exits, allowing another worker to take over automatically.
    """
    global _lock_file
    from utils.constants import DATA_DIR_CACHE

    lock_path = os.path.join(DATA_DIR_CACHE, 'push_scheduler.lock')
    lock_file = None
    try:
        lock_file = open(lock_path, 'w')
        if sys.platform == 'win32':
            msvcrt.locking(lock_file.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        lock_file.write(str(os.getpid()))
        lock_file.flush()
        _lock_file = lock_file
        return True
    except Exception:
        if lock_file is not None:
            try:
                lock_file.close()
            except Exception as close_err:
                logger.debug('Failed to close lock file during cleanup: %s', close_err)
        _lock_file = None
        return False


def _release_lock() -> None:
    global _lock_file
    if not _lock_file:
        return
    lf, _lock_file = _lock_file, None
    try:
        if sys.platform == 'win32':
            # Seek to 0 to match where the lock was acquired before unlocking
            lf.seek(0)
            msvcrt.locking(lf.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            fcntl.flock(lf.fileno(), fcntl.LOCK_UN)
    except Exception as e:
        try:
            logger.error(f"Error releasing push scheduler lock: {e}")
        except ValueError, OSError:
            pass  # Log stream already closed during process shutdown
    finally:
        # Close even when unlocking failed above - otherwise the OS lock (and the
        # file descriptor itself) outlives this call, leaking a handle every time
        # unlock raises instead of just on the happy path.
        try:
            lf.close()
        except Exception:
            pass  # Best-effort close; fd may already be invalid during shutdown


def start() -> None:
    global _scheduler_thread
    if _scheduler_thread and _scheduler_thread.is_alive():
        return
    if not _acquire_lock():
        logger.debug("Push scheduler already running in another worker - skipping")
        return
    _stop_event.clear()
    _scheduler_thread = threading.Thread(target=_run, name='push-scheduler', daemon=True)
    _scheduler_thread.start()


def stop() -> None:
    _stop_event.set()
    _release_lock()
