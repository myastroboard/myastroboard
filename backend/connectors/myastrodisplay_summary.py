"""
The one payload a MyAstroDisplay screen polls (``GET /api/myastrodisplay/v1/summary``).

Built only from what MyAstroBoard already computes - the per-location caches, the events
aggregator, the user's Plan My Night - so a poll never runs an astronomy calculation. The
wire format (API v1) is documented field by field in docs/MYASTRODISPLAY_API.md; adding a field
keeps v1, removing one or changing its meaning needs v2.

Every feature package is imported lazily inside the functions that need it: ``cache/`` and
``observation/`` import ``connectors/`` at module level (same rule as mqtt_payloads.py).

Times the screen shows are ``HH:MM`` strings in the location's timezone (24 h; the user's
``time_format`` preference rides along so the firmware can render 12 h). Coordinates never
leave the server: the screen gets the location's name and timezone only.
"""

import hashlib
import json
import os
import re
import zoneinfo
from datetime import UTC, date, datetime, timedelta, tzinfo
from functools import lru_cache
from importlib import resources
from typing import Any
from zoneinfo import ZoneInfo

from connectors.mqtt_payloads import num, to_iso
from connectors.myastrodisplay_devices import display_settings
from utils.logging_config import get_logger

logger = get_logger(__name__)

_HHMM = re.compile(r'^([01]\d|2[0-3]):[0-5]\d$')

API_VERSION = 1

# Verdict thresholds on the 0-100 score, the web sky widget's (score >= 6 fair, < 4 bad, on 0-10)
GO_THRESHOLD = 60
BOF_THRESHOLD = 40

# The hour-by-hour window: 12 one-hour bars, 18:00 -> 06:00 local
HOURLY_START_HOUR = 18
HOURLY_BARS = 12

MAX_EVENTS = 6
# The planets an event can name in ``bodies``: same keys as the ``planets`` block
PLANET_KEYS = ('mercury', 'venus', 'mars', 'jupiter', 'saturn', 'uranus', 'neptune')
# The hour-by-hour weather: this many rows from the hour running now (weather_forecast holds 12)
WEATHER_ROWS = 8
# The coming nights after tonight, from the Moon planner (7 nights, tonight included)
MAX_NIGHTS = 7
MAX_TARGETS = 3
# Notable events after tonight's: how many, how far ahead, and which importance levels
MAX_UPCOMING = 3
UPCOMING_DAYS = 60
UPCOMING_IMPORTANCE = frozenset({'critical', 'high', 'medium'})
# Space station passes come almost every night: tonight's are in ``events``, later ones are no countdown
UPCOMING_EXCLUDED_KINDS = frozenset({'iss_pass', 'css_pass'})
# A forecast row stands for "now" only this close to it: an older cache gives null, not old values
CURRENT_ROW_MAX_AGE_S = 90 * 60
# Minutes before an event the screen plays its reminder animation, per event kind; kinds not
# listed get none. ISS/CSS passes last minutes, so the reminder has to come early enough to go out.
ALERT_MINUTES: dict[str, int] = {
    'iss_pass': 10,
    'css_pass': 10,
    'iss_solar_transit': 10,
    'iss_lunar_transit': 10,
    'css_solar_transit': 10,
    'css_lunar_transit': 10,
    'solar_eclipse': 15,
    'lunar_eclipse': 15,
    'lunar_occultation': 15,
}

# Translated strings the firmware shows, so it ships no translations: label -> i18n key
# What the screen shows before it has a token (setup, pairing): served by /info, unauthenticated,
# and repeated in every summary so a screen sent back to pairing (revoked) keeps its user's language
SETUP_LABEL_KEYS: dict[str, str] = {
    'pairing_title': 'myastrodisplay.device_pairing_title',
    'pairing_hint': 'myastrodisplay.device_pairing_hint',
    'pairing_expired': 'myastrodisplay.device_pairing_expired',
    'paired': 'myastrodisplay.device_paired',
    'server_unreachable': 'myastrodisplay.device_server_unreachable',
    'connector_disabled': 'myastrodisplay.device_connector_disabled',
    'decimal_separator': 'myastrodisplay.device_decimal_separator',
    'update_title': 'myastrodisplay.device_update_title',
    'update_restarting': 'myastrodisplay.device_update_restarting',
}

LABEL_KEYS: dict[str, str] = {
    'verdict_go': 'myastrodisplay.device_verdict_go',
    'verdict_bof': 'myastrodisplay.device_verdict_bof',
    'verdict_nogo': 'myastrodisplay.device_verdict_nogo',
    'verdict_unknown': 'myastrodisplay.device_verdict_unknown',
    'now': 'myastrodisplay.device_now',
    'tonight': 'myastrodisplay.device_tonight',
    'sky_day': 'myastrodisplay.device_sky_day',
    'sky_civil': 'myastrodisplay.device_sky_civil',
    'sky_nautical': 'myastrodisplay.device_sky_nautical',
    'sky_astro': 'myastrodisplay.device_sky_astro',
    'sky_night': 'myastrodisplay.device_sky_night',
    'hourly': 'myastrodisplay.device_hourly',
    'events': 'myastrodisplay.device_events',
    'no_events': 'myastrodisplay.device_no_events',
    'plan': 'myastrodisplay.device_plan',
    'plan_upcoming': 'myastrodisplay.device_plan_upcoming',
    'starts': 'myastrodisplay.device_starts',
    'targets': 'myastrodisplay.device_targets',
    'next': 'myastrodisplay.device_next',
    'ends': 'myastrodisplay.device_ends',
    'clouds': 'myastrodisplay.device_clouds',
    'seeing': 'myastrodisplay.device_seeing',
    'transparency': 'myastrodisplay.device_transparency',
    'best_window': 'myastrodisplay.device_best_window',
    'in_minutes': 'myastrodisplay.device_in_minutes',
    'happening_now': 'myastrodisplay.device_happening_now',
    'moon': 'myastrodisplay.device_moon',
    'dusk': 'myastrodisplay.device_dusk',
    'dawn': 'myastrodisplay.device_dawn',
    'sun_moon': 'myastrodisplay.device_sun_moon',
    'rise': 'myastrodisplay.device_rise',
    'set': 'myastrodisplay.device_set',
    'weather': 'myastrodisplay.device_weather',
    'temperature': 'myastrodisplay.device_temperature',
    'dew_point': 'myastrodisplay.device_dew_point',
    'dew_risk': 'myastrodisplay.device_dew_risk',
    'precipitation': 'myastrodisplay.device_precipitation',
    'wind': 'myastrodisplay.device_wind',
    'nights': 'myastrodisplay.device_nights',
    'next_dark_night': 'myastrodisplay.device_next_dark_night',
    'no_dark_night': 'myastrodisplay.device_no_dark_night',
    'dark_hours': 'myastrodisplay.device_dark_hours',
    'targets_title': 'myastrodisplay.device_targets_title',
    'best_at': 'myastrodisplay.device_best_at',
    'planets': 'myastrodisplay.device_planets',
    'transit': 'myastrodisplay.device_transit',
    'new_moon': 'myastrodisplay.device_new_moon',
    'full_moon': 'myastrodisplay.device_full_moon',
    'waxing': 'myastrodisplay.device_waxing',
    'waning': 'myastrodisplay.device_waning',
    'in_days': 'myastrodisplay.device_in_days',
    'today': 'myastrodisplay.device_today',
    'tomorrow': 'myastrodisplay.device_tomorrow',
    'upcoming': 'myastrodisplay.device_upcoming',
    'alert_clear': 'myastrodisplay.device_alert_clear',
    'alert_clouds': 'myastrodisplay.device_alert_clouds',
    'alert_dark': 'myastrodisplay.device_alert_dark',
    **SETUP_LABEL_KEYS,
}

# Short weekday names, Monday first (datetime.weekday()), for the ``day`` texts ("Thu 18")
WEEKDAY_KEYS = tuple(
    f'myastrodisplay.device_weekday_{day}' for day in ('mon', 'tue', 'wed', 'thu', 'fri', 'sat', 'sun')
)

# SkyTonight object types -> the picture class the screen draws, first match wins (lowercase
# substrings of ``object_type``); anything else is ``other``. Documented in docs/MYASTRODISPLAY_API.md.
TARGET_TYPES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ('planetary_nebula', ('planetary',)),
    ('supernova_remnant', ('remnant',)),
    ('globular_cluster', ('globular',)),
    ('cluster_nebula', ('cluster + nebul', 'cluster+nebul', 'cl+n', 'n+cl', 'bn+oc')),
    ('galaxy_group', ('galaxy pair', 'galaxy group', 'galaxy cluster', 'galaxy duo', 'ggroup', 'gtrpl')),
    ('galaxy', ('galaxy',)),
    ('dark_nebula', ('dark', 'molecular')),
    ('nebula', ('nebula', 'hii')),
    ('open_cluster', ('open cluster', 'star cluster', 'star cloud', 'association')),
    ('star', ('star', 'nova', 'cataclysmic')),
)


class SummaryNotReady(Exception):
    """The caches of the screen's location are not computed yet (the API answers 503)."""


# --- Small helpers ------------------------------------------------------------------------


def _tz(name: Any) -> tzinfo:
    try:
        return ZoneInfo(str(name or 'UTC'))
    except Exception:
        return UTC


def _tzif_footer(data: bytes) -> str | None:
    """The POSIX TZ rule a TZif file (version 2 or later) ends with, or None."""
    if not data.startswith(b'TZif') or data[4:5] in (b'\x00', b''):
        return None
    footer = data.rstrip(b'\n').rsplit(b'\n', 1)[-1]
    try:
        rule = footer.decode('ascii')
    except UnicodeDecodeError:
        return None
    return rule or None


@lru_cache(maxsize=64)
def posix_tz(name: str) -> str | None:
    """POSIX TZ string of an IANA zone (``Europe/Paris`` -> ``CET-1CEST,M3.5.0,M10.5.0/3``).

    The ESP32's newlib only understands POSIX rules, so the screen gets one next to the IANA name;
    taken from the same zone data Python uses (system zoneinfo, else the tzdata package), so it
    never goes stale against the server. None when the zone is unknown.
    """
    if name in ('UTC', 'Etc/UTC'):
        return 'UTC0'
    try:
        ZoneInfo(name)
    except Exception:
        return None
    parts = name.split('/')
    if any(part in ('', '.', '..') for part in parts):
        return None
    for root in zoneinfo.TZPATH:
        path = os.path.join(root, *parts)
        if os.path.isfile(path):
            with open(path, 'rb') as handle:
                return _tzif_footer(handle.read())
    try:
        return _tzif_footer(resources.files('tzdata.zoneinfo').joinpath(*parts).read_bytes())
    except Exception:
        return None


def _local(value: Any, tz: tzinfo) -> datetime | None:
    """Any cache timestamp shape as an aware datetime in ``tz`` (naive strings are local)."""
    iso = to_iso(value, tz)
    if not iso:
        return None
    try:
        return datetime.fromisoformat(iso).astimezone(tz)
    except ValueError:
        return None


def _hhmm(value: Any, tz: tzinfo) -> str | None:
    when = _local(value, tz)
    return when.strftime('%H:%M') if when else None


def _score(observation_score: Any) -> int | None:
    """The 0-10 observation score as 0-100, None when unknown."""
    value = num(observation_score)
    if value is None:
        return None
    return max(0, min(100, round(value * 10)))


def verdict(score: int | None) -> str:
    """go / bof / nogo for a 0-100 score, unknown without one."""
    if score is None:
        return 'unknown'
    if score >= GO_THRESHOLD:
        return 'go'
    if score >= BOF_THRESHOLD:
        return 'bof'
    return 'nogo'


def _translator(language: str) -> Any:
    from utils.i18n_utils import I18nManager

    return I18nManager(language)


def _translated(manager: Any, key: str, fallback: str) -> str:
    """``key`` in the manager's language, ``fallback`` when no language has it."""
    text = manager.t(key)
    return fallback if text == key else text


def _i18n_key(value: Any) -> str:
    """A name as the web interface makes it an i18n key (``strToTranslateKey``): ``Ursa Major`` -> ``ursa_major``."""
    from utils import slugify_location_name

    return slugify_location_name(str(value or ''), fallback='').replace('-', '_')


def _day_label(manager: Any, day: date) -> str:
    """Short translated weekday and day of month (``Thu 18``, ``jeu. 18``): the firmware has no translations."""
    return f'{manager.t(WEEKDAY_KEYS[day.weekday()])} {day.day}'


def _day_block(manager: Any, day: date | None) -> dict[str, str] | None:
    return {'date': day.isoformat(), 'day': _day_label(manager, day)} if day else None


def _cache(name: str, location_id: str) -> dict[str, Any] | None:
    try:
        from cache import cache_store  # lazy: cache/ imports connectors/ at module level

        entry = cache_store.load_location_cache(name, location_id) or {}
        data = entry.get('data')
        return data if isinstance(data, dict) else None
    except Exception as exc:
        logger.debug(f"MyAstroDisplay: cache {name} for {location_id} unavailable: {exc}")
        return None


def hourly_window(now: datetime) -> tuple[datetime, datetime]:
    """The 18:00 -> 06:00 window of the night ahead (or of the one running, before 06:00)."""
    day = now.date() if now.hour >= HOURLY_START_HOUR - HOURLY_BARS else now.date() - timedelta(days=1)
    start = datetime(day.year, day.month, day.day, HOURLY_START_HOUR, tzinfo=now.tzinfo)
    return start, start + timedelta(hours=HOURLY_BARS)


# --- Locations ------------------------------------------------------------------------------


def resolve_locations(config: dict[str, Any], user: Any, device: dict[str, Any]) -> tuple[str, list[dict[str, Any]]]:
    """``(effective mode, locations to show)`` for a screen; the first location is the main one.

    A fixed or rotation choice the user lost access to falls back to "follow my default
    location" without touching the stored choice (the My screens list shows the effective
    mode, so the user sees it happened).
    """
    from utils.repo_config import (  # lazy: utils.repo_config pulls the auth module
        get_install_default_location,
        get_locations_for_user,
        get_user_location_prefs,
    )

    accessible = get_locations_for_user(config, user)
    by_id = {loc['id']: loc for loc in accessible if isinstance(loc, dict) and loc.get('id')}
    mode = device.get('location_mode')
    wanted = [i for i in (device.get('location_ids') or []) if i in by_id]
    if mode == 'fixed' and wanted:
        return 'fixed', [by_id[wanted[0]]]
    if mode == 'rotation' and len(wanted) >= 2:
        return 'rotation', [by_id[i] for i in wanted]

    default_id = get_user_location_prefs(user)['default_location_id']
    if default_id in by_id:
        return 'default', [by_id[default_id]]
    install_default = get_install_default_location(config)
    if install_default.get('id') in by_id:
        return 'default', [by_id[install_default['id']]]
    if accessible:
        return 'default', [accessible[0]]
    return 'default', [install_default]


# --- Location blocks --------------------------------------------------------------------------


def _location_block(location: dict[str, Any]) -> dict[str, Any]:
    tz_name = str(location.get('timezone') or 'UTC')
    return {'id': location.get('id'), 'name': location.get('name'), 'tz': tz_name, 'tz_posix': posix_tz(tz_name)}


def _row_time(row: Any) -> datetime | None:
    if not isinstance(row, dict):
        return None
    return _local(row.get('date') or row.get('datetime'), UTC)


def _nearest_row(rows: list[Any], now: datetime) -> dict[str, Any]:
    """The forecast row closest to ``now``, or {} when none is within CURRENT_ROW_MAX_AGE_S."""
    best: dict[str, Any] = {}
    best_gap: float | None = None
    for row in rows:
        when = _row_time(row)
        if when is None:
            continue
        gap = abs((when - now).total_seconds())
        if gap <= CURRENT_ROW_MAX_AGE_S and (best_gap is None or gap < best_gap):
            best, best_gap = row, gap
    return best


def _current_row(rows: list[Any], now: datetime) -> dict[str, Any]:
    """The hour running at ``now`` (latest row not after it), or {} when the forecast is stale.

    The cache's ``current_conditions`` is only its first hourly row, undated: after a restart on an
    old cache it would show conditions from days ago as current, so the hour is picked by date.
    """
    best: dict[str, Any] = {}
    best_when: datetime | None = None
    for row in rows:
        when = _row_time(row)
        if when is None or when > now or (now - when).total_seconds() > CURRENT_ROW_MAX_AGE_S:
            continue
        if best_when is None or when > best_when:
            best, best_when = row, when
    return best


def _now_block(location_id: str, now: datetime) -> dict[str, Any]:
    astro = _cache('astro_weather', location_id) or {}
    current = _current_row(astro.get('hourly_data') or [], now)
    forecast = _cache('weather_forecast', location_id) or {}
    row = _nearest_row(forecast.get('hourly') or [], now)
    score = _score(current.get('observation_score'))
    cloud = num(row.get('cloud_cover'), 0)
    return {
        'score': score,
        'verdict': verdict(score),
        'clouds_pct': int(cloud) if cloud is not None else None,
        'seeing': num(current.get('seeing_pickering'), 1),
        'transparency': num(current.get('transparency_score'), 1),
    }


def _night_bounds(location_id: str, tz: tzinfo) -> tuple[datetime | None, datetime | None]:
    sun = (_cache('sun_report', location_id) or {}).get('sun') or {}
    return _local(sun.get('astronomical_dusk'), tz), _local(sun.get('astronomical_dawn'), tz)


def _aligned_dusk(dusk: datetime, start: datetime, end: datetime) -> datetime:
    """A dusk moved by whole days onto the evening of the 18:00 -> 06:00 window."""
    while dusk > end:
        dusk -= timedelta(days=1)
    while dusk < start - timedelta(hours=HOURLY_BARS):
        dusk += timedelta(days=1)
    return dusk


def _aligned_night(
    dusk: datetime | None, dawn: datetime | None, start: datetime, end: datetime
) -> tuple[datetime | None, datetime | None]:
    """Dusk and dawn moved by whole days onto the 18:00 -> 06:00 window.

    The sun report holds the next dusk and the next dawn: after midnight its dusk is already
    tomorrow evening's, and in the evening its dawn can still be this morning's.
    """
    if dusk is None or dawn is None:
        return None, None
    dusk = _aligned_dusk(dusk, start, end)
    while dawn <= dusk:
        dawn += timedelta(days=1)
    while dawn - dusk > timedelta(days=1):
        dawn -= timedelta(days=1)
    return dusk, dawn


def _hourly_block(location_id: str, tz: tzinfo, now: datetime) -> list[dict[str, Any]]:
    """12 bars, 18:00 -> 06:00 local; ``score`` None for an hour without forecast (already past)."""
    start, end = hourly_window(now.astimezone(tz))
    rows = (_cache('astro_weather', location_id) or {}).get('hourly_data') or []
    by_hour: dict[datetime, int | None] = {}
    is_day: dict[datetime, bool] = {}
    for row in rows:
        if not isinstance(row, dict):
            continue
        when = _local(row.get('datetime'), tz)
        if when is None:
            continue
        hour = when.replace(minute=0, second=0, microsecond=0)
        by_hour[hour] = _score(row.get('observation_score'))
        if row.get('is_day') is not None:
            is_day[hour] = bool(row.get('is_day'))
    dusk, dawn = _aligned_night(*_night_bounds(location_id, tz), start, end)

    bars: list[dict[str, Any]] = []
    for offset in range(HOURLY_BARS):
        hour = start + timedelta(hours=offset)
        middle = hour + timedelta(minutes=30)
        if dusk and dawn:
            night = dusk <= middle <= dawn
        else:
            night = is_day.get(hour) is False
        bars.append({'t': hour.strftime('%H:%M'), 'score': by_hour.get(hour), 'night': night})
    return bars


def _tonight_block(location_id: str, tz: tzinfo, hourly: list[dict[str, Any]]) -> dict[str, Any]:
    """The best hour of the dark part of the window, and the best observing window."""
    dark = [bar['score'] for bar in hourly if bar['night'] and bar['score'] is not None]
    best_score = max(dark) if dark else None
    best = (_cache('best_window_practical', location_id) or {}).get('best_window') or {}
    return {
        'score': best_score,
        'verdict': verdict(best_score),
        'best_start': _hhmm(best.get('start'), tz),
        'best_end': _hhmm(best.get('end'), tz),
    }


# Summary field -> sun report field, evening first then morning; all from the same night.
TWILIGHT_FIELDS = {
    'sunset': 'sunset',
    'civil_dusk': 'civil_dusk',
    'nautical_dusk': 'nautical_dusk',
    'astro_dusk': 'astronomical_dusk',
    'astro_dawn': 'astronomical_dawn',
    'nautical_dawn': 'nautical_dawn',
    'civil_dawn': 'civil_dawn',
    'sunrise': 'sunrise',
}


def _night_block(location_id: str, tz: tzinfo, manager: Any) -> dict[str, Any]:
    """Sun and twilight times (``None`` when the Sun does not reach that altitude) and the Moon.

    The Moon waxes while its next full Moon comes before its next new Moon (``moon_report``).
    """
    sun = (_cache('sun_report', location_id) or {}).get('sun') or {}
    moon = (_cache('moon_report', location_id) or {}).get('moon') or {}
    illumination = num(moon.get('illumination_percent'), 0)
    next_full = _local(moon.get('next_full_moon'), tz)
    next_new = _local(moon.get('next_new_moon'), tz)
    return {
        **{field: _hhmm(sun.get(source), tz) for field, source in TWILIGHT_FIELDS.items()},
        'moon': {
            'phase_pct': int(illumination) if illumination is not None else None,
            'rise': _hhmm(moon.get('next_moonrise'), tz),
            'set': _hhmm(moon.get('next_moonset'), tz),
            'waxing': next_full < next_new if next_full and next_new else None,
            'next_new': _day_block(manager, next_new.date() if next_new else None),
            'next_full': _day_block(manager, next_full.date() if next_full else None),
        },
    }


def sky_track_start(now: datetime, tz: tzinfo) -> datetime:
    """Local noon opening the 24 h holding the coming (or running) night: today's, or yesterday's before noon."""
    local = now.astimezone(tz)
    day = local.date() if local.hour >= 12 else local.date() - timedelta(days=1)
    return datetime(day.year, day.month, day.day, 12, tzinfo=tz)


def _altitudes(values: Any, first: int, count: int) -> list[int | None] | None:
    if not isinstance(values, list) or len(values) < first + count:
        return None
    return [
        round(v) if isinstance(v, int | float) and not isinstance(v, bool) else None
        for v in values[first : first + count]
    ]


def _sky_track_block(location_id: str, tz: tzinfo, now: datetime) -> dict[str, Any] | None:
    """Sun and Moon altitude, whole degrees, every 30 min over 24 h from local noon (``horizon_graph``).

    Sliced out of the 48 h the cache job computes, so a poll runs no calculation and the block only
    changes at noon. ``None`` when the cache is missing or does not cover the window.
    """
    track = (_cache('horizon_graph', location_id) or {}).get('sky_track') or {}
    cached_start = _local(track.get('start'), tz)
    step = track.get('step_min')
    if cached_start is None or not isinstance(step, int) or isinstance(step, bool) or step <= 0:
        return None
    start = sky_track_start(now, tz)
    offset_min = (start - cached_start).total_seconds() / 60
    if offset_min < 0 or offset_min % step:
        return None
    first, count = int(offset_min // step), 24 * 60 // step + 1
    sun = _altitudes(track.get('sun'), first, count)
    moon = _altitudes(track.get('moon'), first, count)
    if sun is None or moon is None:
        return None
    return {
        'start': start.isoformat(timespec='seconds'),
        'start_at': int(start.timestamp()),
        'step_min': step,
        'sun': sun,
        'moon': moon,
    }


# --- Weather, coming nights, targets, planets ----------------------------------------------------


def _dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _int(value: Any) -> int | None:
    rounded = num(value, 0)
    return int(rounded) if rounded is not None else None


def _weather_block(location_id: str, tz: tzinfo, now: datetime) -> list[dict[str, Any]]:
    """Up to WEATHER_ROWS forecast hours from the one running now (``weather_forecast``).

    Empty when the cache has no row for the hour running now (stale or missing), the rule of ``now``.
    """
    rows = (_cache('weather_forecast', location_id) or {}).get('hourly') or []
    current = _current_row(rows, now)
    first = _row_time(current)
    if first is None:
        return []
    dated = sorted(
        ((when, row) for row in rows if (when := _row_time(row)) is not None and when >= first),
        key=lambda pair: pair[0],
    )
    start, end = hourly_window(now.astimezone(tz))
    dusk, dawn = _aligned_night(*_night_bounds(location_id, tz), start, end)
    result: list[dict[str, Any]] = []
    for when, row in dated[:WEATHER_ROWS]:
        local = when.astimezone(tz)
        middle = local + timedelta(minutes=30)
        if dusk and dawn:
            night = dusk <= middle <= dawn
        else:
            night = row.get('is_day') is not None and not row.get('is_day')
        result.append(
            {
                't': local.strftime('%H:%M'),
                'clouds_pct': _int(row.get('cloud_cover')),
                'temp_c': num(row.get('temperature_2m'), 1),
                'dew_point_c': num(row.get('dew_point_2m'), 1),
                'precip_pct': _int(row.get('precipitation_probability')),
                'wind_kmh': num(row.get('wind_speed_10m'), 1),
                'night': night,
            }
        )
    return result


def _nights_block(location_id: str, tz: tzinfo, now: datetime, manager: Any) -> list[dict[str, Any]]:
    """The nights after tonight from the Moon planner: how dark each one gets, soonest first.

    Moon and Sun only: no forecast scores a night beyond the 24 h of ``astro_weather``. A night is
    named by the date of its evening.
    """
    tonight = hourly_window(now.astimezone(tz))[0].date()
    result: list[dict[str, Any]] = []
    for night in (_cache('moon_planner', location_id) or {}).get('next_7_nights') or []:
        if not isinstance(night, dict):
            continue
        try:
            day = date.fromisoformat(str(night.get('date')))
        except ValueError:
            continue
        if day <= tonight:
            continue
        dark_hours = _dict(night.get('dark_hours'))
        moon = _dict(night.get('moon'))
        result.append(
            {
                **(_day_block(manager, day) or {}),
                'dark_score': _int(night.get('astrophoto_score')),
                'dark_h': num(dark_hours.get('strict'), 1),
                'moon_pct': _int(moon.get('illumination_percent')),
            }
        )
    result.sort(key=lambda entry: entry['date'])
    return result[:MAX_NIGHTS]


def target_type(object_type: Any) -> str:
    """The picture class of a SkyTonight object type (TARGET_TYPES), ``other`` when none matches."""
    text = str(object_type or '').lower()
    for kind, needles in TARGET_TYPES:
        if any(needle in text for needle in needles):
            return kind
    return 'other'


def _hhmm_text(value: Any) -> str | None:
    """An ``HH:MM`` string as SkyTonight writes it (already local), None for anything else."""
    return value if isinstance(value, str) and _HHMM.match(value) else None


def _night_not_over(metadata: Any, tz: tzinfo, now: datetime) -> bool:
    """A calculation describes the night running or ahead, not one already over (a server off for days)."""
    end = _local(metadata.get('night_end'), tz) if isinstance(metadata, dict) else None
    return end is not None and end > now


def _targets_block(location_id: str, tz: tzinfo, now: datetime, manager: Any) -> list[dict[str, Any]]:
    """SkyTonight's best deep-sky targets tonight, in the order of the web table (AstroScore)."""
    try:
        from skytonight.skytonight_storage import get_dso_results_file  # lazy: feature package
        from utils.constellation_names import full_constellation_name
        from utils.json_file_cache import load_shared_json

        data = load_shared_json(get_dso_results_file(location_id), default={}) or {}
    except Exception as exc:
        logger.debug(f"MyAstroDisplay: SkyTonight results for {location_id} unavailable: {exc}")
        return []
    if not isinstance(data, dict) or not _night_not_over(data.get('metadata'), tz, now):
        return []
    result: list[dict[str, Any]] = []
    for row in data.get('deep_sky') or []:
        if len(result) >= MAX_TARGETS:
            break
        if not isinstance(row, dict) or not row.get('preferred_name'):
            continue
        observation = _dict(row.get('observation'))
        object_type = str(row.get('object_type') or '')
        constellation = full_constellation_name(row.get('constellation'))
        max_alt = num(observation.get('max_altitude'), 0)
        result.append(
            {
                'name': str(row.get('preferred_name'))[:40],
                'type': target_type(object_type),
                'type_label': _translated(manager, f'skytonight.type_{_i18n_key(object_type)}', object_type) or None,
                'constellation': (
                    _translated(manager, f'constellations.{_i18n_key(constellation)}', constellation)
                    if constellation
                    else None
                ),
                'magnitude': num(row.get('magnitude'), 1),
                'max_alt': int(max_alt) if max_alt is not None else None,
                'best_time': _hhmm_text(observation.get('max_altitude_time')),
            }
        )
    return result


def _planets_block(location_id: str, tz: tzinfo, now: datetime, manager: Any) -> list[dict[str, Any]]:
    """The planets above 10 deg during tonight's night (``planets_tonight`` cache), ordered by transit.

    That night runs from civil dusk to civil dawn (planets show in twilight). Empty without the
    cache, or when the cached night is already over.
    """
    data = _cache('planets_tonight', location_id) or {}
    night = data.get('night') if isinstance(data.get('night'), dict) else None
    end = _local(night.get('end'), tz) if night else None
    if end is None or end <= now:
        return []
    entries: list[tuple[datetime | None, dict[str, Any]]] = []
    for planet in data.get('planets') or []:
        if not isinstance(planet, dict) or not planet.get('visible') or not planet.get('id'):
            continue
        key = str(planet.get('id'))
        max_alt = num(planet.get('max_altitude_deg'), 0)
        transit = _local(planet.get('transit'), tz)
        entries.append(
            (
                transit,
                {
                    'name': _translated(manager, f'planets.{key}', key.capitalize()),
                    'key': key,
                    'rise': _hhmm(planet.get('rise'), tz),
                    'transit': transit.strftime('%H:%M') if transit else None,
                    'set': _hhmm(planet.get('set'), tz),
                    'best_time': _hhmm(planet.get('best_time'), tz),
                    'max_alt': int(max_alt) if max_alt is not None else None,
                    'magnitude': num(planet.get('magnitude'), 1),
                },
            )
        )
    entries.sort(key=lambda pair: (pair[0] is None, pair[0] or now))
    return [entry for _transit, entry in entries]


def _ready(location_id: str) -> bool:
    return bool(_cache('astro_weather', location_id) or _cache('sun_report', location_id))


# --- Events -------------------------------------------------------------------------------------

# Kinds that last the whole night, sent at that evening's dusk and listed until 06:00. A meteor
# shower belongs to the night nearest its maximum (the local noon-to-noon span holding it); a
# comet's time is only a date (a noon-UTC marker of its perihelion day), so it is that evening's.
NIGHT_LONG_KINDS = frozenset({'meteor_shower', 'comet_appearance'})

# Sun report fields tried in turn for that dusk, when the Sun does not get low enough for the first.
EVENT_DUSK_FIELDS = ('astronomical_dusk', 'nautical_dusk', 'sunset')


def _evening_dusk(location_id: str, tz: tzinfo, start: datetime, end: datetime) -> datetime | None:
    """Dusk of the window's evening: astronomical, else nautical, else sunset; ``None`` without any."""
    sun = (_cache('sun_report', location_id) or {}).get('sun') or {}
    for field in EVENT_DUSK_FIELDS:
        dusk = _local(sun.get(field), tz)
        if dusk is not None:
            return _aligned_dusk(dusk, start, end)
    return None


def _aggregated_events(location: dict[str, Any], language: str) -> list[Any]:
    """Every event the aggregator builds from the location's caches, titles in ``language``."""
    location_id = str(location.get('id') or '')
    names = (
        'solar_eclipse',
        'lunar_eclipse',
        'aurora',
        'iss_passes',
        'css_passes',
        'moon_planner',
        'planetary_events',
        'special_phenomena',
        'solar_system_events',
    )
    caches = {name: _cache(name, location_id) for name in names}
    try:
        from utils.events_aggregator import EventsAggregator

        aggregator = EventsAggregator(
            float(location.get('latitude') or 0.0),
            float(location.get('longitude') or 0.0),
            str(location.get('timezone') or 'UTC'),
            language=language,
        )
        events = aggregator.aggregate_all_events(
            solar_eclipse_data=caches['solar_eclipse'],
            lunar_eclipse_data=caches['lunar_eclipse'],
            aurora_data=caches['aurora'],
            iss_passes_data=caches['iss_passes'],
            css_passes_data=caches['css_passes'],
            moon_phases_data=caches['moon_planner'],
            planetary_events_data=caches['planetary_events'],
            special_phenomena_data=caches['special_phenomena'],
            solar_system_events_data=caches['solar_system_events'],
        )
    except Exception as exc:
        logger.debug(f"MyAstroDisplay: events for {location_id} unavailable: {exc}")
        return []
    return list(events.get('upcoming_events') or [])


def _event_kind(event: dict[str, Any]) -> str:
    return str(event.get('event_type') or 'custom_event').strip().lower().replace(' ', '_')


def _is_tonights(kind: str, when: datetime, window_start: datetime, window_end: datetime) -> bool:
    """A night-long event belongs to tonight: a shower by its maximum, a comet by its date marker."""
    if kind == 'meteor_shower':
        return window_start - timedelta(hours=6) <= when < window_end + timedelta(hours=6)
    return when.astimezone(UTC).date() == window_start.date()


def _event_blocks(
    location: dict[str, Any], language: str, now: datetime, manager: Any
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """``(events, upcoming)``: tonight's events (now -> 06:00) and the notable ones after them, translated,
    soonest first, from one aggregation.

    ``upcoming`` needs ``manager`` for its ``day`` texts and stays empty without one.
    """
    location_id = str(location.get('id') or '')
    tz = _tz(location.get('timezone'))
    local_now = now.astimezone(tz)
    window_start, window_end = hourly_window(local_now)
    tonight: list[tuple[datetime, dict[str, Any]]] = []
    later: list[tuple[datetime, dict[str, Any]]] = []
    for event in _aggregated_events(location, language):
        if not isinstance(event, dict):
            continue
        when = _local(event.get('peak_time') or event.get('start_time'), tz)
        if when is None:
            continue
        kind = _event_kind(event)
        title = str(event.get('title') or '')[:80]
        if kind in NIGHT_LONG_KINDS and _is_tonights(kind, when, window_start, window_end):
            dusk = _evening_dusk(location_id, tz, window_start, window_end)
            # It lasts the whole night: listed until 06:00, not only 30 minutes past dusk
            if dusk is not None and dusk <= window_end:
                tonight.append((dusk, _event_item(dusk, kind, title, event)))
            continue
        if kind not in NIGHT_LONG_KINDS and local_now - timedelta(minutes=30) <= when <= window_end:
            tonight.append((when, _event_item(when, kind, title, event)))
            continue
        if (
            manager is not None
            and window_end < when <= local_now + timedelta(days=UPCOMING_DAYS)
            and event.get('importance') in UPCOMING_IMPORTANCE
            and kind not in UPCOMING_EXCLUDED_KINDS
        ):
            # A comet's time is only a date marker (noon UTC of its perihelion day): no time of day
            dated = when.astimezone(UTC).date() if kind == 'comet_appearance' else when.date()
            later.append(
                (
                    when,
                    {
                        **(_day_block(manager, dated) or {}),
                        't': None if kind == 'comet_appearance' else when.strftime('%H:%M'),
                        'kind': kind,
                        'title': title,
                        'importance': event.get('importance'),
                    },
                )
            )
    tonight.sort(key=lambda pair: pair[0])
    later.sort(key=lambda pair: pair[0])
    return [item for _when, item in tonight[:MAX_EVENTS]], [item for _when, item in later[:MAX_UPCOMING]]


def event_bodies(names: list[Any]) -> list[str]:
    """The planets among the names, as ``planets[].key``; the Moon and the stars are left out."""
    keys = [str(name or '').strip().lower() for name in names]
    return [key for key in keys if key in PLANET_KEYS]


def _event_item(when: datetime, kind: str, title: str, event: dict[str, Any]) -> dict[str, Any]:
    return {
        't': when.strftime('%H:%M'),
        'at': when.isoformat(timespec='seconds'),
        'kind': kind,
        'title': title,
        'bodies': event_bodies([event.get('planet'), event.get('planet2')]),
        'importance': event.get('importance'),
        'alert_min': ALERT_MINUTES.get(kind),
    }


# --- Plan ---------------------------------------------------------------------------------------


def _plan_end(payload: dict[str, Any]) -> str:
    plan = payload.get('plan') or {}
    ends = [str(e.get('timeline_end')) for e in (plan.get('entries') or []) if isinstance(e, dict)]
    ends = [e for e in ends if e and e != 'None']
    return max(ends) if ends else str(plan.get('night_end') or '')


def _plan_start(payload: dict[str, Any]) -> str:
    plan = payload.get('plan') or {}
    starts = [str(e.get('timeline_start')) for e in (plan.get('entries') or []) if isinstance(e, dict)]
    starts = [s for s in starts if s and s != 'None']
    return min(starts) if starts else str(plan.get('night_start') or '')


def _combination_name(user_id: str, combination_id: Any) -> str | None:
    if not combination_id:
        return None
    try:
        from equipment import equipment_profiles  # lazy: feature package

        combo = equipment_profiles.get_combination(user_id, str(combination_id))
        return str(combo.get('name')) if combo and combo.get('name') else None
    except Exception as exc:
        logger.debug(f"MyAstroDisplay: combination {combination_id} unavailable: {exc}")
        return None


def _plan_block(user_id: str, username: str, config: dict[str, Any]) -> dict[str, Any] | None:
    """Tonight's plan of the user, whatever the screen's location.

    With several plans for tonight (one per equipment combination) the one running now wins,
    then the one ending last; ``others`` counts the rest (the screen shows "+N").
    """
    try:
        from observation.plan_my_night import get_plan_with_timeline, list_user_plan_combination_ids  # lazy

        payloads = []
        for combination_id in list_user_plan_combination_ids(user_id):
            payload = get_plan_with_timeline(user_id, username, combination_id=combination_id)
            if payload.get('state') == 'current' and payload.get('plan'):
                payloads.append(payload)
    except Exception as exc:
        logger.debug(f"MyAstroDisplay: plans of {user_id} unavailable: {exc}")
        return None
    if not payloads:
        return None
    payloads.sort(key=lambda p: (bool((p.get('timeline') or {}).get('is_inside_night')), _plan_end(p)), reverse=True)
    chosen = payloads[0]
    plan = chosen.get('plan') or {}
    timeline = chosen.get('timeline') or {}
    entries = [e for e in (plan.get('entries') or []) if isinstance(e, dict)]

    from utils.repo_config import get_location_by_id  # lazy: utils.repo_config pulls the auth module

    location = get_location_by_id(config, plan.get('location_id')) if plan.get('location_id') else None
    tz = _tz((location or {}).get('timezone'))

    current = chosen.get('current_banner') or {}
    current_id = timeline.get('current_target_id')
    upcoming = [e for e in entries if not e.get('done') and e.get('id') != current_id]
    if current_id:
        index = next((i for i, e in enumerate(entries) if e.get('id') == current_id), None)
        if index is not None:
            upcoming = [e for e in entries[index + 1 :] if not e.get('done')]
    progress = num(timeline.get('progress_percent'), 0)
    return {
        'state': 'in_progress' if timeline.get('is_inside_night') else 'upcoming',
        'name': _combination_name(user_id, plan.get('combination_id')),
        # The plan's own copy of the name once its owner can no longer use the preset
        'location_name': ((location or {}).get('name') if chosen.get('site_available', True) else None)
        or plan.get('location_name'),
        'target': current.get('name') if current else None,
        'target_ends': _hhmm(current.get('timeline_end'), tz) if current else None,
        'next': upcoming[0].get('name') if upcoming else None,
        'starts': _hhmm(_plan_start(chosen), tz),
        'ends': _hhmm(_plan_end(chosen), tz),
        'progress_pct': int(progress) if progress is not None else 0,
        'targets_total': len(entries),
        'targets_done': sum(1 for e in entries if e.get('done')),
        'others': len(payloads) - 1,
    }


# --- Assembly -----------------------------------------------------------------------------------


def _language(user: Any) -> str:
    prefs = getattr(user, 'preferences', None)
    language = prefs.get('language') if isinstance(prefs, dict) else None
    return language if isinstance(language, str) and language else 'en'


def _time_format(user: Any) -> str:
    prefs = getattr(user, 'preferences', None)
    value = prefs.get('time_format') if isinstance(prefs, dict) else None
    return value if value in ('12h', '24h') else 'auto'


def labels(language: str, keys: dict[str, str] | None = None) -> dict[str, str]:
    """The screen's texts in ``language`` (English for a missing translation); every label by default."""
    manager = _translator(language)
    return {label: manager.t(key) for label, key in (keys or LABEL_KEYS).items()}


def build_summary(
    config: dict[str, Any], user: Any, device: dict[str, Any], poll_interval_s: int, now: datetime | None = None
) -> dict[str, Any]:
    """The summary of one screen. Raises SummaryNotReady before its location's first cache run."""
    now = now or datetime.now(UTC)
    mode, locations = resolve_locations(config, user, device)
    main = locations[0]
    main_id = str(main.get('id') or '')
    if not _ready(main_id):
        raise SummaryNotReady(main_id)

    tz = _tz(main.get('timezone'))
    language = _language(user)
    manager = _translator(language)
    hourly = _hourly_block(main_id, tz, now)
    events, upcoming = _event_blocks(main, language, now, manager)
    summary: dict[str, Any] = {
        'api': API_VERSION,
        'generated_at': now.astimezone(tz).isoformat(timespec='seconds'),
        'next_poll_s': poll_interval_s,
        'language': language,
        'time_format': _time_format(user),
        'location_mode': mode,
        'location': _location_block(main),
        'now': _now_block(main_id, now),
        'tonight': _tonight_block(main_id, tz, hourly),
        'night': _night_block(main_id, tz, manager),
        'sky_track': _sky_track_block(main_id, tz, now),
        'hourly': hourly,
        'weather': _weather_block(main_id, tz, now),
        'nights': _nights_block(main_id, tz, now, manager),
        'targets': _targets_block(main_id, tz, now, manager),
        'planets': _planets_block(main_id, tz, now, manager),
        'rotation': [],
        'events': events,
        'upcoming': upcoming,
        'plan': _plan_block(str(user.user_id), str(user.username), config),
        'labels': labels(language),
        'display': display_settings(device),
    }
    if mode == 'rotation':
        for location in locations:
            location_id = str(location.get('id') or '')
            location_tz = _tz(location.get('timezone'))
            summary['rotation'].append(
                {
                    'location': _location_block(location),
                    'now': _now_block(location_id, now),
                    'tonight': _tonight_block(location_id, location_tz, _hourly_block(location_id, location_tz, now)),
                    'night': _night_block(location_id, location_tz, manager),
                }
            )
    return summary


def etag(summary: dict[str, Any]) -> str:
    """Strong ETag of a summary, ignoring ``generated_at`` (a 304 when nothing else moved)."""
    stable = {k: v for k, v in summary.items() if k != 'generated_at'}
    digest = hashlib.sha256(json.dumps(stable, sort_keys=True, default=str).encode('utf-8')).hexdigest()
    return f'"{digest[:32]}"'
