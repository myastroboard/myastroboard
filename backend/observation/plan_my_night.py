"""Plan My Night storage and business logic."""

import copy
import csv
import io
import json
import os
import re
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

import numpy as np

from db import documents, queries
from observation.observation_sessions import _pdf_text
from observation.record_fields import number_or_label
from skytonight import skytonight_targets
from skytonight.skytonight_calculator import (
    _horizon_floor_array,
    _local_sidereal_time_hours,
    _meridian_transit_from_lst,
    _meridian_transit_time,
)
from utils.csv_cells import csv_text
from utils.json_values import text_or_empty
from utils.logging_config import get_logger

if TYPE_CHECKING:
    from matplotlib.axes import Axes

    from utils.i18n_utils import I18nManager

logger = get_logger(__name__)

# user_documents kind of a plan; the document key is the combination id, or
# _COMBINATION_ID_DEFAULT for the "no equipment selected" plan
PLAN_KIND = 'plan'

_COMBINATION_ID_DEFAULT = 'default'

# All system-generated IDs are UUID v4 strings produced by uuid.uuid4()
_UUID_RE = re.compile(
    r'^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$',
    re.IGNORECASE,
)


def _is_valid_user_id(user_id: str | None) -> bool:
    """Return True only when user_id matches the UUID v4 format used by auth.py."""
    return bool(user_id) and bool(_UUID_RE.match(str(user_id)))


def _is_valid_combination_id(combination_id: str | None) -> bool:
    """Return True for 'default' or a UUID string used as an equipment combination identifier."""
    if not combination_id:
        return False
    if combination_id == _COMBINATION_ID_DEFAULT:
        return True
    return bool(_UUID_RE.match(str(combination_id)))


def _now() -> datetime:
    return datetime.now().astimezone()


def _to_iso(value: datetime) -> str:
    return value.astimezone().isoformat()


def plan_date_for(night_start: Any) -> str:
    """Return the ``plan_date`` a plan starting at *night_start* gets: its server-local date, or ``''``."""
    night_start_dt = _parse_datetime(night_start)
    return night_start_dt.date().isoformat() if night_start_dt else ''


def _parse_datetime(value: Any) -> datetime | None:
    if not value:
        return None
    if isinstance(value, datetime):
        return value.astimezone()

    text = str(value).strip()
    if not text:
        return None

    try:
        return datetime.fromisoformat(text).astimezone()
    except ValueError:
        pass

    # Legacy moon endpoint format: YYYY-MM-DD HH:MM
    try:
        return datetime.strptime(text, '%Y-%m-%d %H:%M').astimezone()
    except ValueError:
        return None


# ---------------------------------------------------------------------------
# Altitude-time data + target visibility (shared by the PDF export, the live
# timeline warning badges, and the schedule optimizer below)
# ---------------------------------------------------------------------------

_VISIBILITY_OK_THRESHOLD = 0.95


def _load_alttime(alttime_file: str, location_id: str | None) -> dict[str, Any] | None:
    """Load a target's cached altitude-time series JSON for the given location preset."""
    if not alttime_file:
        return None
    from skytonight.skytonight_storage import alttime_file_name, get_alttime_dir

    path = os.path.normpath(os.path.join(get_alttime_dir(location_id), alttime_file_name(str(alttime_file))))
    if not os.path.isfile(path):
        return None
    try:
        with open(path, encoding='utf-8') as fh:
            return json.load(fh)
    except Exception:
        return None


def _parse_utc(s: Any) -> datetime | None:
    """Parse an ISO timestamp to a UTC-aware datetime.

    Bare timestamps with no offset (as stored in alttime JSON, e.g.
    '2026-07-18T06:00:00') are assumed to already be UTC.
    """
    if not s:
        return None
    try:
        text = str(s).strip()
        if text.endswith('Z'):
            dt = datetime.fromisoformat(text[:-1]).replace(tzinfo=UTC)
        else:
            dt = datetime.fromisoformat(text)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=UTC)
            else:
                dt = dt.astimezone(UTC)
        return dt
    except Exception:
        return None


def _clip_alttime_series(
    times_utc: list[Any], altitudes: list[Any], start_dt: datetime, end_dt: datetime
) -> tuple[Any, ...]:
    """Clip parallel (time, altitude) arrays to [start_dt, end_dt], interpolating the boundary points."""
    if not times_utc or not altitudes or not start_dt or not end_dt or start_dt >= end_dt:
        return [], []
    pts = []
    for raw_t, a in zip(times_utc, altitudes, strict=False):
        dt = _parse_utc(raw_t)
        if dt is not None and a is not None:
            pts.append((dt, float(a)))
    if not pts:
        return [], []

    def _lerp(p0: tuple[Any, ...], p1: tuple[Any, ...], x: datetime) -> tuple[Any, ...]:
        span = (p1[0] - p0[0]).total_seconds()
        assert span > 0, (
            f'Invariant violated: interpolation points must be strictly increasing in time; '
            f'p0={p0[0]!r}, p1={p1[0]!r}, span_seconds={span!r}'
        )
        frac = (x - p0[0]).total_seconds() / span
        return x, p0[1] + frac * (p1[1] - p0[1])

    out = []
    for i, p in enumerate(pts):
        prev = pts[i - 1] if i > 0 else None
        nxt = pts[i + 1] if i < len(pts) - 1 else None
        if prev and prev[0] < start_dt < p[0]:
            out.append(_lerp(prev, p, start_dt))
        if start_dt <= p[0] <= end_dt:
            out.append(p)
        if nxt and p[0] < end_dt < nxt[0]:
            out.append(_lerp(p, nxt, end_dt))
    if not out:
        return [], []
    xs, ys = zip(*out, strict=False)
    return list(xs), list(ys)


def _observable_runs(
    times_utc: list[Any],
    altitudes: list[Any],
    azimuths: list[Any] | None,
    alt_min: float,
    alt_max: float,
    horizon_profile: list[dict[str, Any]] | None,
    night_start: datetime | None,
    night_end: datetime | None,
) -> list[tuple[datetime, datetime]]:
    """Return contiguous (start, end) UTC windows where a target's altitude sits
    within [alt_min, alt_max] (raised by the custom horizon profile, if any),
    clipped to [night_start, night_end].

    Run edges are linearly interpolated between samples so they reflect the
    actual threshold crossing rather than the nearest 15-minute sample.
    """
    if not times_utc or not altitudes or not night_start or not night_end or night_end <= night_start:
        return []

    times: list[datetime] = []
    for raw_t in times_utc:
        parsed_t = _parse_utc(raw_t)
        if parsed_t is None:
            return []
        times.append(parsed_t)
    floors = [alt_min] * len(altitudes)
    if horizon_profile and azimuths:
        try:
            az_arr = np.array([float(a) if a is not None else 0.0 for a in azimuths], dtype=np.float64)
            horizon_floors = _horizon_floor_array(az_arr, horizon_profile)
            floors = [max(alt_min, float(hf)) for hf in horizon_floors]
        except Exception:
            floors = [alt_min] * len(altitudes)

    # margin >= 0 means observable at that sample (within both the floor and the ceiling)
    margins: list[float | None] = []
    for t, a, floor in zip(times, altitudes, floors, strict=False):
        if t is None or a is None:
            margins.append(None)
            continue
        margins.append(min(float(a) - floor, alt_max - float(a)))

    def _crossing(i: int, j: int) -> datetime:
        t0, m0 = times[i], margins[i]
        t1, m1 = times[j], margins[j]
        if m0 is None or m1 is None or m0 == m1:
            return t0
        frac = max(0.0, min(1.0, m0 / (m0 - m1)))
        return t0 + (t1 - t0) * frac

    runs: list[tuple[datetime, datetime]] = []
    run_start: datetime | None = None
    for i, m in enumerate(margins):
        observable = m is not None and m >= 0
        prev_margin = margins[i - 1] if i > 0 else None
        if observable and run_start is None:
            run_start = _crossing(i - 1, i) if prev_margin is not None and prev_margin < 0 else times[i]
        elif not observable and run_start is not None:
            run_end = _crossing(i - 1, i) if prev_margin is not None else times[i - 1]
            runs.append((run_start, run_end))
            run_start = None
    if run_start is not None:
        runs.append((run_start, times[-1]))

    clipped = []
    for start, end in runs:
        s = max(start, night_start)
        e = min(end, night_end)
        if e > s:
            clipped.append((s, e))
    return clipped


def _coverage_for_window(
    runs: list[tuple[datetime, datetime]],
    window_start: datetime | None,
    window_end: datetime | None,
) -> float:
    """Fraction (0..1) of [window_start, window_end] covered by any of the given runs."""
    if not runs or not window_start or not window_end or window_end <= window_start:
        return 0.0
    total = (window_end - window_start).total_seconds()
    if total <= 0:
        return 0.0  # pragma: no cover - unreachable: window_end > window_start is already guaranteed above
    covered = 0.0
    for start, end in runs:
        s = max(start, window_start)
        e = min(end, window_end)
        if e > s:
            covered += (e - s).total_seconds()
    return max(0.0, min(1.0, covered / total))


def _visibility_summary(
    runs: list[tuple[datetime, datetime]],
    window_start: datetime | None,
    window_end: datetime | None,
) -> dict[str, Any]:
    """Summarize how well a target's real visibility runs line up with a planned window."""
    coverage = _coverage_for_window(runs, window_start, window_end)
    if coverage >= _VISIBILITY_OK_THRESHOLD:
        status = 'ok'
    elif coverage > 0:
        status = 'partial'
    else:
        status = 'none'

    visible_from: datetime | None = None
    visible_until: datetime | None = None
    if window_start and window_end:
        overlapping = [r for r in runs if r[1] > window_start and r[0] < window_end]
        if overlapping:
            visible_from, visible_until = max(
                overlapping, key=lambda r: min(r[1], window_end) - max(r[0], window_start)
            )
        else:
            future_runs = [r for r in runs if r[0] >= window_end]
            next_run = min(future_runs, key=lambda r: r[0]) if future_runs else (runs[0] if runs else None)
            if next_run:
                visible_from, visible_until = next_run

    return {
        'status': status,
        'coverage_percent': round(coverage * 100.0, 1),
        'visible_from': _to_iso(visible_from) if visible_from else None,
        'visible_until': _to_iso(visible_until) if visible_until else None,
    }


def _compute_entry_visibility(
    entry: dict[str, Any],
    location_id: str | None,
    night_start: datetime | None,
    night_end: datetime | None,
    window_start: datetime | None,
    window_end: datetime | None,
    cache: dict[str, Any],
) -> dict[str, Any] | None:
    """Compute a single entry's visibility summary for a given planned [window_start, window_end]."""
    alttime_file = entry.get('alttime_file')
    if not alttime_file or not window_start or not window_end or not night_start or not night_end:
        return None
    if alttime_file not in cache:
        cache[alttime_file] = _load_alttime(alttime_file, location_id)
    data = cache[alttime_file]
    if not data or not data.get('times_utc'):
        return None

    alt_min = float(data.get('altitude_constraint_min', 30))
    alt_max = float(data.get('altitude_constraint_max', 80))
    horizon_profile = data.get('horizon_profile') or []
    runs = _observable_runs(
        data['times_utc'],
        data.get('altitudes') or [],
        data.get('azimuths'),
        alt_min,
        alt_max,
        horizon_profile,
        night_start,
        night_end,
    )
    return _visibility_summary(runs, window_start, window_end)


# ---------------------------------------------------------------------------
# Meridian flip estimator (v1.4)
# ---------------------------------------------------------------------------

_MERIDIAN_FLIP_EARLY_MINUTES = 10

# Optimizer flip-aware tie-break: targets whose observable runs start within this many
# minutes of each other count as "starting together" and are ordered by whichever must
# flip soonest. Real altitude data almost never produces two bit-identical run starts,
# so an exact-equality tie-break would essentially never fire.
_FLIP_TIE_BREAK_WINDOW_MINUTES = 20


def _ra_to_hours(value: Any) -> float | None:
    """Parse a stored RA (``HHh MMm SSs``, ``HH:MM:SS`` or a bare decimal) to hours [0, 24).

    A bare decimal is read as decimal hours when it is in ``[0, 24)`` (the form
    ``SkyTonightCoordinates.ra_hours`` and the combination recommender emit) and as
    decimal degrees when it is ``>= 24`` (only degrees can reach that range).
    """
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    match = re.match(r'(\d+)\s*h\s*(\d+)\s*m\s*([\d.]+)\s*s?', text, re.IGNORECASE)
    if not match:
        match = re.match(r'(\d+):(\d+):([\d.]+)', text)
    if match:
        return (int(match.group(1)) + int(match.group(2)) / 60.0 + float(match.group(3)) / 3600.0) % 24.0
    try:
        number = float(text)
    except TypeError, ValueError:
        return None
    return (number if 0.0 <= number < 24.0 else number / 15.0) % 24.0


def _transit_datetime_from_hhmm(hhmm: str, night_start: datetime, night_end: datetime) -> datetime | None:
    """Resolve an ``HH:MM`` local wall-clock transit time to a datetime inside the night window."""
    try:
        hour, minute = (int(part) for part in hhmm.split(':'))
    except TypeError, ValueError:
        return None
    candidate = night_start.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if candidate < night_start:
        candidate += timedelta(days=1)
    if night_start <= candidate <= night_end:
        return candidate
    return None


def _plan_site_available(user_id: str, location_id: str | None) -> bool:
    """Whether the plan's owner can (still) use the location preset the plan is pinned to.

    Its altitude curves and position are read live from the preset, so they stop with the
    access; the plan itself (targets, hours, location name) is the user's own and stays.
    """
    if not location_id:
        return True  # a plan from before the location presets
    from utils.auth import user_manager  # lazy: utils.auth is not needed to load this module
    from utils.repo_config import get_locations_for_user, load_config

    user = user_manager.get_user_by_id(user_id)
    return any(location.get('id') == location_id for location in get_locations_for_user(load_config(), user))


def _plan_location_latlon(location_id: str | None) -> tuple[float | None, float | None]:
    """Resolve a pinned plan location id to (latitude, longitude) in degrees."""
    if not location_id:
        return None, None
    try:
        from utils.repo_config import get_location_by_id, load_config

        preset = get_location_by_id(load_config(), location_id)
        if not preset:
            return None, None
        latitude = preset.get('latitude')
        longitude = preset.get('longitude')
        if latitude is None or longitude is None:
            return None, None
        return float(latitude), float(longitude)
    except TypeError, ValueError, ImportError:
        return None, None


def _flip_lst_start_hours(
    mount: dict[str, Any] | None,
    lon: float | None,
    night_start: datetime | None,
) -> float | None:
    """Local sidereal time at ``night_start`` for the meridian-flip estimator, or None.

    Resolved once per plan (one Astropy call) and threaded into ``_entry_transit_and_flip``
    for every entry, so the transit projection is O(1) per entry on the Plan My Night
    poll path instead of a minute-step sidereal scan of the night.
    """
    if mount is None or not mount.get('meridian_flip_required') or lon is None or not night_start:
        return None
    return _local_sidereal_time_hours(night_start, lon)


def _resolve_plan_mount(user_id: str, combination_id: str | None) -> dict[str, Any] | None:
    """Resolve a plan's pinned combination (own or shared) to its mount dict, or None.

    Lazy import: equipment_profiles imports plan_my_night for its delete guards, so a
    module-level import here would close the cycle.
    """
    if not combination_id:
        return None
    try:
        from equipment import equipment_profiles
    except ImportError:  # pragma: no cover - equipment package always present in practice
        return None

    combo = equipment_profiles.find_accessible_combination(user_id, combination_id)
    mount_id = (combo or {}).get('mount_id')
    if not mount_id:
        return None

    mount = equipment_profiles.get_mount(user_id, mount_id)
    if mount is None:
        own_by_id, shared_by_id = equipment_profiles.index_owned_and_shared_equipment(user_id)
        mount = own_by_id.get(mount_id) or shared_by_id.get(mount_id)
    # get_mount already normalizes; the shared/index fallback returns the stored dict
    # verbatim, so backfill the v1.4 meridian-flip fields for pre-v1.4 mount files here too.
    return equipment_profiles.normalize_mount_flip_fields(mount)


def _entry_transit_and_flip(
    entry: dict[str, Any],
    mount: dict[str, Any] | None,
    lat: float | None,
    lon: float | None,
    night_start: datetime | None,
    night_end: datetime | None,
    lst_start_hours: float | None = None,
) -> tuple[datetime | None, datetime | None]:
    """Return (meridian_transit, flip_time) datetimes for an entry, or (None, None).

    ``flip_time = transit + mount.meridian_flip_delay_min``. Both are None whenever the
    mount does not flip, the location/RA cannot be resolved, or the target does not
    transit during the night window.

    ``lst_start_hours`` is the local sidereal time at ``night_start`` (see
    ``_local_sidereal_time_hours``). When the caller precomputes it once for the whole
    plan, the transit is an O(1) projection instead of a per-entry minute-step scan of
    the night - the callers here run on the 30-60 s Plan My Night poll path.
    """
    if (
        mount is None
        or not mount.get('meridian_flip_required')
        or lat is None
        or lon is None
        or not night_start
        or not night_end
        or night_end <= night_start
    ):
        return None, None
    ra_hours = _ra_to_hours(entry.get('ra'))
    if ra_hours is None:
        return None, None
    if lst_start_hours is not None:
        transit_hhmm = _meridian_transit_from_lst(ra_hours, night_start, night_end, lst_start_hours)
    else:
        transit_hhmm = _meridian_transit_time(ra_hours, night_start, night_end, lat, lon)
    if not transit_hhmm:
        return None, None
    transit_dt = _transit_datetime_from_hhmm(transit_hhmm, night_start, night_end)
    if transit_dt is None:
        return None, None
    delay_min = float(mount.get('meridian_flip_delay_min') or 0.0)
    return transit_dt, transit_dt + timedelta(minutes=delay_min)


def _flip_state_for_slot(
    flip_time: datetime | None,
    slot_start: datetime | None,
    slot_end: datetime | None,
) -> str:
    """Classify a flip time against a planned slot: none / after / mid / early."""
    if flip_time is None or slot_start is None or slot_end is None:
        return 'none'
    if flip_time < slot_start:
        return 'none'
    if flip_time >= slot_end:
        return 'after'
    if flip_time <= slot_start + timedelta(minutes=_MERIDIAN_FLIP_EARLY_MINUTES):
        return 'early'
    return 'mid'


def _compute_entry_meridian_flip(
    entry: dict[str, Any],
    slot_start: datetime | None,
    slot_end: datetime | None,
    mount: dict[str, Any] | None,
    lat: float | None,
    lon: float | None,
    night_start: datetime | None,
    night_end: datetime | None,
    lst_start_hours: float | None = None,
) -> dict[str, Any]:
    """Estimate the meridian-flip state for one plan timeline entry.

    States:
      - ``unknown``: no mount could be resolved from the plan's combination - never guess.
      - ``none``: flip not required, no meridian transit tonight, or the flip falls before
        the entry's slot starts.
      - ``after``: flip at or after the slot end.
      - ``mid``: flip strictly inside the slot.
      - ``early``: flip within the first 10 minutes of the slot.

    ``flip_time`` (ISO) and ``lost_minutes`` (the mount's flip dead time) are returned for
    the tooltip whenever a transit was found.
    """
    if mount is None:
        return {'state': 'unknown'}

    transit_dt, flip_time = _entry_transit_and_flip(entry, mount, lat, lon, night_start, night_end, lst_start_hours)
    if flip_time is None:
        return {'state': 'none'}

    return {
        'state': _flip_state_for_slot(flip_time, slot_start, slot_end),
        'flip_time': _to_iso(flip_time),
        'transit_time': _to_iso(transit_dt) if transit_dt else None,
        'lost_minutes': round(float(mount.get('meridian_flip_duration_min') or 0.0), 1),
    }


def _plan_doc_key(combination_id: str | None) -> str:
    """Document key of a plan: the combination id, or the default key when there is none."""
    if combination_id and _is_valid_combination_id(combination_id):
        return combination_id
    return _COMBINATION_ID_DEFAULT


def list_user_plan_combination_ids(user_id: str) -> list[str | None]:
    """Combination id of every stored plan of this user (None for the no-combination plan)."""
    if not _is_valid_user_id(user_id):
        return []
    return [
        None if doc_key == _COMBINATION_ID_DEFAULT else doc_key
        for doc_key, _payload in documents.list_user_documents(user_id, PLAN_KIND)
    ]


def _default_payload(user_id: str, username: str | None = None) -> dict[str, Any]:
    return {
        'user_id': user_id,
        'username': username or 'unknown',
        'created_at': _to_iso(_now()),
        'updated_at': _to_iso(_now()),
        'plan': None,
    }


def load_user_plan(user_id: str, username: str | None = None, combination_id: str | None = None) -> dict[str, Any]:
    if not _is_valid_user_id(user_id):
        raise ValueError(f'Invalid user_id format: {user_id!r}')
    try:
        payload = documents.get_document(user_id, PLAN_KIND, _plan_doc_key(combination_id))
    except Exception as error:
        logger.error(f'Error loading plan for user {user_id}: {error}')
        return _default_payload(user_id, username)

    if not isinstance(payload, dict):
        if payload is not None:
            logger.error(f'Stored plan of user {user_id} is malformed; starting from an empty one')
        return _default_payload(user_id, username)

    payload.setdefault('user_id', user_id)
    if username:
        payload['username'] = username
    payload.setdefault('username', username or 'unknown')
    payload.setdefault('created_at', _to_iso(_now()))
    payload.setdefault('updated_at', _to_iso(_now()))

    plan = payload.get('plan')
    if plan is not None and not isinstance(plan, dict):
        payload['plan'] = None

    return payload


def validate_plan_data(payload: Any) -> tuple[bool, str]:
    """Validate a plan payload before it is stored."""
    if not isinstance(payload, dict):
        return False, 'JSON root must be an object'

    if 'user_id' not in payload:
        return False, "Missing 'user_id'"

    plan = payload.get('plan')
    if plan is not None:
        if not isinstance(plan, dict):
            return False, "'plan' must be an object or null"
        if not isinstance(plan.get('entries', []), list):
            return False, "'plan.entries' must be a list"

        for index, entry in enumerate(plan.get('entries', [])):
            if not isinstance(entry, dict):
                return False, f'Entry {index} must be an object'
            if not entry.get('id'):
                return False, f'Entry {index} missing id'
            if not entry.get('name'):
                return False, f'Entry {index} missing name'
    return True, ''


def save_user_plan(
    user_id: str, payload: dict[str, Any], username: str | None = None, combination_id: str | None = None
) -> bool:
    """Validate and store one plan (one transaction, nothing half-written)."""
    if not _is_valid_user_id(user_id):
        raise ValueError(f'Invalid user_id format: {user_id!r}')
    try:
        payload['user_id'] = user_id
        if username:
            payload['username'] = username
        payload.setdefault('username', username or 'unknown')
        payload.setdefault('created_at', _to_iso(_now()))
        payload['updated_at'] = _to_iso(_now())

        is_valid, error_message = validate_plan_data(payload)
        if not is_valid:
            raise ValueError(error_message)

        documents.put_document(user_id, PLAN_KIND, payload, _plan_doc_key(combination_id))
        return True
    except Exception as error:
        logger.error(f'Error saving plan for user {user_id}: {error}')
        return False


def _normalize_name(name: str) -> str:
    return skytonight_targets.normalize_object_name(name)


def _target_group_id(catalogue: str, name: str) -> str:
    entry = skytonight_targets.get_lookup_entry(catalogue, name)
    return str(entry.get('group_id', '') or '')


def _target_aliases(catalogue: str, name: str) -> dict[str, str]:
    entry = skytonight_targets.get_lookup_entry(catalogue, name)
    aliases = entry.get('aliases', {}) if isinstance(entry, dict) else {}
    return aliases if isinstance(aliases, dict) else {}


def _entry_matches(entry: dict[str, Any], catalogue: str, name: str) -> bool:
    requested_group = _target_group_id(catalogue, name)
    if requested_group and entry.get('catalogue_group_id') == requested_group:
        return True

    requested_normalized = _normalize_name(name)
    if requested_normalized and requested_normalized == _normalize_name(entry.get('name', '')):
        return True

    aliases = entry.get('catalogue_aliases', {})
    if isinstance(aliases, dict):
        for alias_name in aliases.values():
            if requested_normalized and requested_normalized == _normalize_name(alias_name):
                return True

    return False


def is_target_in_entries(plan_entries: list[Any], catalogue: str, name: str) -> bool:
    """Check if a target matches any of the given pre-loaded plan entries.

    Avoids repeated disk reads when checking many items against the same plan
    (e.g. annotating 1 000 DSO rows in a single API call).
    """
    for entry in plan_entries:
        if _entry_matches(entry, catalogue, name):
            return True
    return False


def is_target_in_current_plan(
    user_id: str, username: str, catalogue: str, name: str, combination_id: str | None = None
) -> bool:
    payload = load_user_plan(user_id, username, combination_id=combination_id)
    plan = payload.get('plan')
    if not plan:
        return False
    if get_plan_state(plan) != 'current':
        return False

    for entry in plan.get('entries', []):
        if _entry_matches(entry, catalogue, name):
            return True

    return False


def _parse_hhmm_to_minutes(value: str) -> int | None:
    text = str(value or '').strip()
    if not text:
        return None
    parts = text.split(':')
    if len(parts) != 2:
        return None
    try:
        hours = int(parts[0])
        minutes = int(parts[1])
    except ValueError:
        return None
    if hours < 0 or minutes < 0 or minutes > 59:
        return None
    total = (hours * 60) + minutes
    return max(0, min(total, 24 * 60))


def _minutes_to_hhmm(minutes: int) -> str:
    safe_minutes = max(0, int(minutes))
    hours = safe_minutes // 60
    remainder = safe_minutes % 60
    return f'{hours:02d}:{remainder:02d}'


def get_plan_state(plan: dict[str, Any] | None, now_dt: datetime | None = None) -> str:
    if not plan:
        return 'none'

    now_value = now_dt or _now()
    night_end = _parse_datetime(plan.get('night_end'))
    if night_end and now_value > night_end:
        return 'previous'

    return 'current'


def _build_target_payload(item_data: dict[str, Any], catalogue: str) -> dict[str, Any]:
    item_name = str(item_data.get('name') or item_data.get('id') or item_data.get('target name') or '').strip()
    group_id = _target_group_id(catalogue, item_name)
    aliases = _target_aliases(catalogue, item_name)

    planned_minutes = 60
    planned_minutes_value = item_data.get('planned_minutes')
    if planned_minutes_value is not None:
        try:
            planned_minutes = int(str(planned_minutes_value))
        except TypeError, ValueError:
            planned_minutes = 60

    return {
        'id': str(uuid.uuid4()),
        'name': item_name[:200],
        'catalogue': catalogue,
        'source_type': str(item_data.get('source_type') or '').strip()[:80] or 'report',
        'target_name': str(item_data.get('target name') or '').strip()[:200],
        'type': str(item_data.get('type') or '').strip()[:80],
        'constellation': str(item_data.get('constellation') or '').strip()[:80],
        'ra': number_or_label(item_data.get('ra') or item_data.get('right ascension')),
        'dec': number_or_label(item_data.get('dec') or item_data.get('declination')),
        'mag': number_or_label(item_data.get('mag') or item_data.get('visual magnitude')),
        'size': number_or_label(item_data.get('size')),
        'foto': number_or_label(item_data.get('foto') or item_data.get('fraction of time observable')),
        'difficulty': str(item_data.get('difficulty') or '').strip()[:80] or None,
        'alttime_file': str(item_data.get('alttime_file') or '').strip()[:200] or group_id,
        'catalogue_group_id': group_id,
        'catalogue_aliases': aliases,
        'planned_minutes': max(0, min(planned_minutes, 24 * 60)),
        'planned_duration': _minutes_to_hhmm(planned_minutes),
        'done': bool(item_data.get('done', False)),
        'created_at': _to_iso(_now()),
        'updated_at': _to_iso(_now()),
    }


def create_or_add_target(
    user_id: str,
    username: str,
    item_data: dict[str, Any],
    catalogue: str,
    night_start: Any,
    night_end: Any,
    duration_hours: float = 0.0,
    combination_id: str | None = None,
    location_id: str | None = None,
    location_name: str | None = None,
) -> tuple[bool, str, dict[str, Any] | None, dict[str, Any] | None]:
    """Add a target to the user's plan for a combination, creating the plan on the first one.

    Returns ``(success, reason, payload, entry)``. A new plan takes a combination of the user, or
    one shared with them ('unknown_combination' otherwise); a plan started with a combination that
    stopped being shared goes on.
    """
    payload = load_user_plan(user_id, username, combination_id=combination_id)
    plan = payload.get('plan')
    now_dt = _now()

    state = get_plan_state(plan, now_dt)
    if state == 'previous':
        return False, 'previous_plan_locked', payload, None

    night_start_dt = _parse_datetime(night_start)
    night_end_dt = _parse_datetime(night_end)
    if not night_start_dt or not night_end_dt or night_end_dt <= night_start_dt:
        return False, 'invalid_night_window', payload, None

    if not plan:
        from equipment import equipment_profiles  # lazy: it imports this module for its delete guards

        combination = equipment_profiles.find_accessible_combination(user_id, combination_id)
        if combination_id and not combination:
            return False, 'unknown_combination', payload, None
        plan = {
            'plan_date': plan_date_for(night_start_dt),
            'night_start': _to_iso(night_start_dt),
            'night_end': _to_iso(night_end_dt),
            'duration_hours': float(duration_hours or 0.0),
            'created_at': _to_iso(now_dt),
            'updated_at': _to_iso(now_dt),
            'combination_id': combination_id or None,
            'combination_name': text_or_empty((combination or {}).get('name'), 200) or None,
            # Pinned at creation (v1.2): the plan's altitude/timeline math stays
            # reproducible - it is never silently recomputed against a different
            # location. location_name is a frozen snapshot for display; the UI
            # shows a warning banner when the viewer's active location differs.
            'location_id': location_id or None,
            'location_name': location_name or None,
            'entries': [],
        }
        payload['plan'] = plan

    entries = plan.setdefault('entries', [])
    item_name = str(item_data.get('name') or item_data.get('id') or item_data.get('target name') or '').strip()

    for entry in entries:
        if _entry_matches(entry, catalogue, item_name):
            return True, 'already_in_plan', payload, entry

    target = _build_target_payload(item_data, catalogue)
    entries.append(target)
    plan['updated_at'] = _to_iso(now_dt)

    if not save_user_plan(user_id, payload, username=username, combination_id=combination_id):
        return False, 'save_failed', payload, None

    return True, 'added', payload, target


def clear_plan(user_id: str, username: str, combination_id: str | None = None) -> bool:
    payload = load_user_plan(user_id, username, combination_id=combination_id)
    payload['plan'] = None
    return save_user_plan(user_id, payload, username=username, combination_id=combination_id)


def clear_all_plans(user_id: str) -> int:
    """Delete all plans of this user. Returns the number of plans deleted."""
    deleted = 0
    for combination_id in list_user_plan_combination_ids(user_id):
        try:
            if documents.delete_document(user_id, PLAN_KIND, _plan_doc_key(combination_id)):
                deleted += 1
        except Exception as err:
            logger.error(f'Error deleting plan {combination_id or _COMBINATION_ID_DEFAULT} of {user_id}: {err}')
    return deleted


def _iter_all_plans() -> Iterator[tuple[str, str, dict[str, Any]]]:
    """``(user_id, doc_key, plan)`` for every stored plan dict (all users)."""
    for user_id, doc_key, payload in documents.list_documents(PLAN_KIND):
        plan = payload.get('plan') if isinstance(payload, dict) else None
        if isinstance(plan, dict):
            yield user_id, doc_key, plan


def count_plans_for_location(location_id: str) -> int:
    """Count plans (all users) pinned to a location preset - pre-delete check."""
    if not location_id:
        return 0
    return queries.count_plans(location_id=location_id)


def delete_plans_for_location(location_id: str) -> int:
    """Cascade-delete every plan (all users) pinned to a deleted location preset.

    Per the v1.2 deletion workflow: unlike Astrodex items (never touched),
    plans pinned to a removed preset are disposable.
    """
    if not location_id:
        return 0
    deleted = 0
    for user_id, doc_key in queries.plans_for_location(location_id):
        try:
            if documents.delete_document(user_id, PLAN_KIND, doc_key):
                deleted += 1
        except Exception as err:
            logger.error(f'Error cascade-deleting plan {doc_key} of {user_id}: {err}')
    if deleted:
        logger.info(f'Cascade-deleted {deleted} plan(s) pinned to location {location_id}')
    return deleted


def count_plans_for_combination(combination_id: str, user_id: str | None = None) -> int:
    """Count plans (of one user, or of all) pinned to an equipment combination - pre-delete check.

    Unlike locations, combinations are never cascade-deleted: deletion is blocked while
    any plan references the combination (see equipment_profiles.delete_combination).
    """
    if not combination_id:
        return 0
    return queries.count_plans(combination_id=combination_id, user_id=user_id)


def purge_legacy_telescope_plans() -> int:
    """Delete plans still keyed by the pre-combination schema (a raw ``telescope_id`` field).

    Plans are daily/ephemeral, so there is no migration path from the old telescope-keyed
    schema - any plan whose ``plan`` dict still contains the legacy ``telescope_id`` key
    (an unambiguous marker: this module never writes that key again) is simply deleted.
    Called once at app startup.
    """
    deleted = 0
    for user_id, doc_key, plan in list(_iter_all_plans()):
        if 'telescope_id' not in plan:
            continue
        try:
            if documents.delete_document(user_id, PLAN_KIND, doc_key):
                deleted += 1
                logger.info(f'Purged legacy telescope-keyed plan {doc_key} of {user_id}')
        except Exception as error:
            logger.error(f'Error purging legacy plan {doc_key} of {user_id}: {error}')
    return deleted


def remove_target(user_id: str, username: str, entry_id: str, combination_id: str | None = None) -> bool:
    payload = load_user_plan(user_id, username, combination_id=combination_id)
    plan = payload.get('plan')
    if not plan:
        return False

    if get_plan_state(plan) == 'previous':
        return False

    entries = plan.get('entries', [])
    before = len(entries)
    plan['entries'] = [entry for entry in entries if entry.get('id') != entry_id]

    if len(plan['entries']) == before:
        return False

    plan['updated_at'] = _to_iso(_now())
    return save_user_plan(user_id, payload, username=username, combination_id=combination_id)


def update_target(
    user_id: str, username: str, entry_id: str, updates: dict[str, Any], combination_id: str | None = None
) -> dict[str, Any] | None:
    payload = load_user_plan(user_id, username, combination_id=combination_id)
    plan = payload.get('plan')
    if not plan:
        return None

    if get_plan_state(plan) == 'previous':
        return None

    entries = plan.get('entries', [])
    target_entry = next((entry for entry in entries if entry.get('id') == entry_id), None)
    if not target_entry:
        return None

    if 'done' in updates:
        target_entry['done'] = bool(updates.get('done'))

    if 'planned_duration' in updates:
        parsed_minutes = _parse_hhmm_to_minutes(str(updates.get('planned_duration')))
        if parsed_minutes is not None:
            target_entry['planned_minutes'] = parsed_minutes
            target_entry['planned_duration'] = _minutes_to_hhmm(parsed_minutes)

    if 'planned_minutes' in updates:
        planned_minutes_value = updates.get('planned_minutes')
        try:
            parsed_minutes = int(str(planned_minutes_value))
            target_entry['planned_minutes'] = max(0, min(parsed_minutes, 24 * 60))
            target_entry['planned_duration'] = _minutes_to_hhmm(target_entry['planned_minutes'])
        except TypeError, ValueError:
            pass  # non-integer planned_minutes - leave field unchanged

    target_entry['updated_at'] = _to_iso(_now())
    plan['updated_at'] = _to_iso(_now())

    if not save_user_plan(user_id, payload, username=username, combination_id=combination_id):
        return None

    return target_entry


def update_plan_meta(
    user_id: str, username: str, updates: dict[str, Any], combination_id: str | None = None
) -> dict[str, Any] | None:
    """Update plan-level metadata fields (e.g. start_delay_minutes)."""
    payload = load_user_plan(user_id, username, combination_id=combination_id)
    plan = payload.get('plan')
    if not plan:
        return None

    if get_plan_state(plan) == 'previous':
        return None

    if 'start_delay_minutes' in updates:
        try:
            delay = max(0, min(int(updates['start_delay_minutes']), 23 * 60 + 59))
        except TypeError, ValueError, OverflowError:
            delay = 0
        plan['start_delay_minutes'] = delay

    plan['updated_at'] = _to_iso(_now())
    if not save_user_plan(user_id, payload, username=username, combination_id=combination_id):
        return None
    return plan


def reorder_target(
    user_id: str, username: str, entry_id: str, new_index: int, combination_id: str | None = None
) -> bool:
    payload = load_user_plan(user_id, username, combination_id=combination_id)
    plan = payload.get('plan')
    if not plan:
        return False

    if get_plan_state(plan) == 'previous':
        return False

    entries = plan.get('entries', [])
    current_index = next((index for index, entry in enumerate(entries) if entry.get('id') == entry_id), None)
    if current_index is None:
        return False

    bounded_new_index = max(0, min(int(new_index), len(entries) - 1))
    if bounded_new_index == current_index:
        return True

    entry = entries.pop(current_index)
    entries.insert(bounded_new_index, entry)
    plan['updated_at'] = _to_iso(_now())

    return save_user_plan(user_id, payload, username=username, combination_id=combination_id)


def pick_active_plan(user_id: str, username: str) -> dict[str, Any] | None:
    """Return the most relevant plan payload across all of the user's plan files.

    Plans are stored per combination, so every plan file (default and combination-specific)
    is checked - a caller has no way to know which combination the user built tonight's plan
    for. Priority: a plan whose timeline is inside the night > any 'current' plan > the first
    non-'none' plan found. None when the user has no usable plan.

    Shared by the push scheduler (N1/N2 triggers) and the MQTT publisher (user device).
    """
    combination_ids = list_user_plan_combination_ids(user_id)
    if not combination_ids:
        logger.debug(f"No plans found for {username}")
        return None

    candidates = []
    for combination_id in combination_ids:
        try:
            payload = get_plan_with_timeline(user_id, username, combination_id=combination_id)
            state = payload.get('state', 'none')
            if state == 'none':
                logger.debug(f"Plan (combination={combination_id}) for {username}: state=none, skipping")
                continue
            logger.debug(
                f"Plan (combination={combination_id}) for {username}: state={state}, "
                f"inside_night={payload.get('timeline', {}).get('is_inside_night')}"
            )
            candidates.append(payload)
        except Exception as e:
            logger.debug(f"Could not load plan (combination={combination_id}) for {username}: {e}")

    if not candidates:
        logger.debug(f"No active plan found for {username}")
        return None

    for p in candidates:
        if p.get('timeline', {}).get('is_inside_night'):
            return p
    for p in candidates:
        if p.get('state') == 'current':
            return p
    return candidates[0]


def get_plan_with_timeline(user_id: str, username: str, combination_id: str | None = None) -> dict[str, Any]:
    payload = load_user_plan(user_id, username, combination_id=combination_id)
    plan = payload.get('plan')
    if not plan:
        return {
            'state': 'none',
            'plan': None,
            'timeline': {
                'progress_percent': 0.0,
                'is_inside_night': False,
                'current_target_id': None,
            },
            'current_banner': None,
        }

    plan_copy = copy.deepcopy(plan)
    state = get_plan_state(plan_copy)
    site_available = _plan_site_available(user_id, plan_copy.get('location_id'))

    entries = plan_copy.get('entries', [])
    night_start = _parse_datetime(plan_copy.get('night_start'))
    night_end = _parse_datetime(plan_copy.get('night_end'))

    now_dt = _now()
    progress_percent = 0.0
    is_inside_night = False
    current_target_id = None

    if night_start and night_end and night_end > night_start:
        total_seconds = (night_end - night_start).total_seconds()
        elapsed_seconds = (now_dt - night_start).total_seconds()
        progress_percent = max(0.0, min(100.0, (elapsed_seconds / total_seconds) * 100.0))
        is_inside_night = night_start <= now_dt <= night_end

        start_delay_minutes = int(plan_copy.get('start_delay_minutes') or 0)
        cursor = night_start + timedelta(minutes=start_delay_minutes)
        location_id = plan_copy.get('location_id')
        alttime_cache: dict[str, Any] = {}
        # Meridian-flip estimator inputs, resolved once for the whole plan (v1.4).
        flip_mount = _resolve_plan_mount(user_id, plan_copy.get('combination_id'))
        flip_lat, flip_lon = _plan_location_latlon(location_id) if site_available else (None, None)
        flip_lst0 = _flip_lst_start_hours(flip_mount, flip_lon, night_start)
        for entry in entries:
            planned_minutes = int(entry.get('planned_minutes') or 0)
            start_dt = cursor
            end_dt = cursor
            if planned_minutes > 0:
                end_dt = cursor + timedelta(minutes=planned_minutes)
            if end_dt > night_end:
                end_dt = night_end

            entry['timeline_start'] = _to_iso(start_dt)
            entry['timeline_end'] = _to_iso(end_dt)
            entry['visibility'] = (
                _compute_entry_visibility(entry, location_id, night_start, night_end, start_dt, end_dt, alttime_cache)
                if site_available
                else None
            )
            entry['meridian_flip'] = _compute_entry_meridian_flip(
                entry, start_dt, end_dt, flip_mount, flip_lat, flip_lon, night_start, night_end, flip_lst0
            )

            if is_inside_night and not entry.get('done') and start_dt <= now_dt <= end_dt:
                current_target_id = entry.get('id')

            cursor = end_dt

    current_entry = next((entry for entry in entries if entry.get('id') == current_target_id), None)

    return {
        'state': state,
        'plan': plan_copy,
        'timeline': {
            'progress_percent': round(progress_percent, 2),
            'is_inside_night': is_inside_night,
            'current_target_id': current_target_id,
        },
        'current_banner': current_entry,
        'site_available': site_available,
    }


# ---------------------------------------------------------------------------
# Schedule optimizer
# ---------------------------------------------------------------------------


def compute_optimized_schedule(user_id: str, username: str, combination_id: str | None = None) -> dict[str, Any] | None:
    """Propose a target order + single initial delay that maximizes each target's
    overlap with its real (altitude-based) visibility window for the night.

    Targets keep running back-to-back (the plan has only one delay slot, before
    the first target - see ``start_delay_minutes``); the optimizer only chooses
    the order and that one delay, it never introduces mid-plan idle gaps.
    """
    payload = load_user_plan(user_id, username, combination_id=combination_id)
    plan = payload.get('plan')
    if not plan:
        return None
    if get_plan_state(plan) == 'previous':
        return None

    entries = plan.get('entries', [])
    if not entries:
        return None

    night_start = _parse_datetime(plan.get('night_start'))
    night_end = _parse_datetime(plan.get('night_end'))
    if not night_start or not night_end or night_end <= night_start:
        return None

    location_id = plan.get('location_id')
    alttime_cache: dict[str, Any] = {}

    # v1.4: flip-aware ordering inputs, resolved once for the whole plan.
    flip_mount = _resolve_plan_mount(user_id, plan.get('combination_id'))
    site_available = _plan_site_available(user_id, location_id)
    flip_lat, flip_lon = _plan_location_latlon(location_id) if site_available else (None, None)
    flip_lst0 = _flip_lst_start_hours(flip_mount, flip_lon, night_start)

    candidates = []
    for entry in entries:
        planned_minutes = int(entry.get('planned_minutes') or 0)
        alttime_file = entry.get('alttime_file')
        data = None
        if alttime_file and site_available:
            if alttime_file not in alttime_cache:
                alttime_cache[alttime_file] = _load_alttime(alttime_file, location_id)
            data = alttime_cache[alttime_file]

        runs: list[tuple[datetime, datetime]] = []
        if data and data.get('times_utc'):
            alt_min = float(data.get('altitude_constraint_min', 30))
            alt_max = float(data.get('altitude_constraint_max', 80))
            horizon_profile = data.get('horizon_profile') or []
            runs = _observable_runs(
                data['times_utc'],
                data.get('altitudes') or [],
                data.get('azimuths'),
                alt_min,
                alt_max,
                horizon_profile,
                night_start,
                night_end,
            )

        duration = timedelta(minutes=planned_minutes)
        warnings: list[str] = []
        fitting = [r for r in runs if (r[1] - r[0]) >= duration]
        if fitting:
            chosen_run = min(fitting, key=lambda r: r[0])
        elif runs:
            chosen_run = max(runs, key=lambda r: r[1] - r[0])
            warnings.append('insufficient_window')
        else:
            chosen_run = (night_start, night_end)
            warnings.append('never_observable')

        _, flip_time = _entry_transit_and_flip(entry, flip_mount, flip_lat, flip_lon, night_start, night_end, flip_lst0)
        candidates.append(
            {
                'entry': entry,
                'run_start': chosen_run[0],
                'runs': runs,
                'warnings': warnings,
                'flip_time': flip_time,
            }
        )

    # Primary order: earliest observable run start (unchanged). Tie-break refinement
    # (v1.4): within each cluster of targets whose runs start within
    # _FLIP_TIE_BREAK_WINDOW_MINUTES of the earliest in that cluster, schedule the one
    # whose meridian flip comes soonest first, so it can finish before flipping. Targets
    # with no flip / unknown mount keep their prior relative order at the back of the
    # cluster, so a plan without a mount reorders exactly as it did before.
    candidates.sort(key=lambda c: c['run_start'])
    if flip_mount is not None:
        tie_window = timedelta(minutes=_FLIP_TIE_BREAK_WINDOW_MINUTES)
        cluster_start = 0
        while cluster_start < len(candidates):
            cluster_end = cluster_start + 1
            anchor = candidates[cluster_start]['run_start']
            while cluster_end < len(candidates) and candidates[cluster_end]['run_start'] - anchor <= tie_window:
                cluster_end += 1
            candidates[cluster_start:cluster_end] = sorted(
                candidates[cluster_start:cluster_end],
                key=lambda c: (0, c['flip_time']) if c['flip_time'] is not None else (1, night_start),
            )
            cluster_start = cluster_end

    cursor = night_start
    preview = []
    for c in candidates:
        entry = c['entry']
        planned_minutes = int(entry.get('planned_minutes') or 0)
        warnings = list(c['warnings'])
        start = max(cursor, c['run_start'])
        if start >= night_end:
            warnings.append('pushed_past_night_end')
            start = night_end
            end = night_end
        else:
            end = start + timedelta(minutes=planned_minutes)
            if end > night_end:
                warnings.append('truncated')
                end = night_end

        flip_time = c['flip_time']
        flip_state = _flip_state_for_slot(flip_time, start, end)
        preview.append(
            {
                'id': entry.get('id'),
                'name': entry.get('name') or entry.get('target_name'),
                'start': _to_iso(start),
                'end': _to_iso(end),
                'visibility': _visibility_summary(c['runs'], start, end),
                'warnings': warnings,
                'meridian_flip': (
                    {'state': flip_state, 'flip_time': _to_iso(flip_time)}
                    if flip_time is not None
                    else {'state': 'unknown' if flip_mount is None else 'none'}
                ),
            }
        )
        cursor = end

    start_delay_minutes = 0
    if preview:  # pragma: no branch - unreachable: preview always has one entry per (already checked non-empty) entries
        first_start = _parse_datetime(preview[0]['start'])
        if first_start:  # pragma: no branch - unreachable: preview[0]['start'] is always a valid _to_iso() round-trip
            start_delay_minutes = max(0, int(round((first_start - night_start).total_seconds() / 60)))

    # Derived straight from the actual placement above (not a separate minutes
    # tally) so it can't drift out of sync with what was really scheduled - e.g.
    # a big mandatory delay before the first visible target shrinks the usable
    # window well below the raw night length, which a simple total-vs-night-length
    # comparison would miss entirely.
    plan_warnings = []
    if any('truncated' in p['warnings'] or 'pushed_past_night_end' in p['warnings'] for p in preview):
        plan_warnings.append('total_duration_exceeds_night')
    if any(p.get('meridian_flip', {}).get('state') in ('mid', 'early') for p in preview):
        plan_warnings.append('flip_mid_session')

    return {
        'order': [p['id'] for p in preview],
        'start_delay_minutes': start_delay_minutes,
        'preview': preview,
        'plan_warnings': plan_warnings,
    }


def apply_optimized_schedule(
    user_id: str,
    username: str,
    combination_id: str | None,
    order: list[str],
    start_delay_minutes: int,
) -> bool:
    """Apply a previously-computed optimized order + initial delay to the plan.

    Rejects the request if the plan changed since the preview was computed
    (e.g. a target was added/removed), since ``order`` would no longer be a
    valid permutation of the current entries.
    """
    payload = load_user_plan(user_id, username, combination_id=combination_id)
    plan = payload.get('plan')
    if not plan:
        return False
    if get_plan_state(plan) == 'previous':
        return False

    entries = plan.get('entries', [])
    entries_by_id = {entry.get('id'): entry for entry in entries}
    if not order or len(order) != len(entries) or set(order) != set(entries_by_id.keys()):
        return False

    plan['entries'] = [entries_by_id[entry_id] for entry_id in order]
    plan['start_delay_minutes'] = max(0, min(int(start_delay_minutes), 23 * 60 + 59))
    plan['updated_at'] = _to_iso(_now())

    return save_user_plan(user_id, payload, username=username, combination_id=combination_id)


def _csv_normalize_ra(val: str | None) -> str:
    """Normalize RA to HH:MM:SS (J2000 sexagesimal)."""
    if val is None:
        return ''
    s = str(val).strip()
    m = re.match(r'(\d+)\s*h\s*(\d+)\s*m\s*([\d.]+)\s*s?', s, re.IGNORECASE)
    if m:
        h, mn, sec = int(m.group(1)), int(m.group(2)), round(float(m.group(3)))
        if sec == 60:
            sec, mn = 0, mn + 1
        return f'{h:02d}:{mn:02d}:{sec:02d}'
    try:
        total_h = float(s) / 15.0
        h = int(total_h)
        mn = int((total_h % 1) * 60)
        sec = round(((total_h % 1) * 60 % 1) * 60)
        if sec == 60:
            sec, mn = 0, mn + 1
        return f'{h:02d}:{mn:02d}:{sec:02d}'
    except ValueError, TypeError:
        return s


def _csv_normalize_dec(val: str | None) -> str:
    """Normalize Dec to ±DD:MM:SS (J2000 sexagesimal)."""
    if val is None:
        return ''
    s = str(val).strip().replace('Â°', '°').replace('Â', '')
    m = re.match(r'([+-]?\s*\d+)\s*[°d]\s*(\d+)\s*[\'m]\s*([\d.]+)', s)
    if m:
        d = int(m.group(1).replace(' ', ''))
        mn = int(m.group(2))
        sec = round(float(m.group(3)))
        if sec == 60:
            sec, mn = 0, mn + 1
        sign = '-' if d < 0 else '+'
        return f'{sign}{abs(d):02d}:{mn:02d}:{sec:02d}'
    try:
        deg = float(s)
        sign = '-' if deg < 0 else '+'
        adeg = abs(deg)
        d = int(adeg)
        mn = int((adeg % 1) * 60)
        sec = round(((adeg % 1) * 60 % 1) * 60)
        if sec == 60:
            sec, mn = 0, mn + 1
        return f'{sign}{d:02d}:{mn:02d}:{sec:02d}'
    except ValueError, TypeError:
        return s


def _csv_fmt_local_hm(iso_str: str | None) -> str:
    """Format an ISO datetime string as local HH:MM."""
    if not iso_str:
        return ''
    try:
        return datetime.fromisoformat(iso_str).strftime('%H:%M')
    except ValueError, TypeError:
        return str(iso_str)


def _csv_fmt_observable_pct(val: float | str | None) -> str:
    """Format a 0-1 fraction as an integer percentage string."""
    if val is None or val == '':
        return ''
    try:
        return f'{float(val) * 100:.0f}%'
    except ValueError, TypeError:
        return str(val)


def serialize_plan_csv(plan_payload: dict[str, Any], labels: dict[str, str] | None = None) -> str:
    labels = labels or {}

    def _label(key: str, fallback: str) -> str:
        return str(labels.get(key) or fallback)

    header = [
        _label('order', 'order'),
        _label('name', 'name'),
        _label('catalogue', 'catalogue'),
        _label('target_name', 'target_name'),
        _label('type', 'type'),
        _label('constellation', 'constellation'),
        _label('ra', 'RA (J2000)'),
        _label('dec', 'Dec (J2000)'),
        _label('mag', 'mag'),
        _label('size', 'size (\'\''),
        _label('observable_pct', 'observable %'),
        _label('planned_minutes', 'duration (min)'),
        _label('timeline_start', 'start'),
        _label('timeline_end', 'end'),
        _label('done', 'done'),
    ]

    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(header)

    plan = plan_payload.get('plan')
    if not plan:
        return output.getvalue()

    for index, entry in enumerate(plan.get('entries', []), start=1):
        cells = [
            index,
            str(entry.get('name', '')),
            str(entry.get('catalogue', '')),
            str(entry.get('target_name', '')),
            str(entry.get('type', '')),
            str(entry.get('constellation', '')),
            _csv_normalize_ra(entry.get('ra')),
            _csv_normalize_dec(entry.get('dec')),
            str(entry.get('mag', '')),
            str(entry.get('size', '')),
            _csv_fmt_observable_pct(entry.get('foto')),
            str(entry.get('planned_minutes', '')),
            _csv_fmt_local_hm(entry.get('timeline_start')),
            _csv_fmt_local_hm(entry.get('timeline_end')),
            _label('done_yes', 'yes') if entry.get('done') else _label('done_no', 'no'),
        ]
        # Every cell: a coordinate or a time that could not be read is written as it was stored
        writer.writerow([csv_text(cell) for cell in cells])

    return output.getvalue()


def get_all_plan_states(user_id: str, username: str, combinations: list[Any]) -> list[Any]:
    """Return a list of plan summaries for each combination plus the default (no-combination) plan.

    Each element: {combination_id, combination_name, state, entries_count, night_start, night_end,
    location_id, location_name, is_valid, is_disabled}. ``location_id``/``location_name`` are the
    plan's pinned location (None when the plan has no entries yet / doesn't exist) - used by the
    "Add to Plan" combination picker to warn against mixing locations on the same combination's
    plan. ``is_valid``/``is_disabled`` (only set on the passed-in ``combinations``, not the
    default/orphaned entries) let that same picker offer only enabled+valid combinations for a
    *new* plan while still showing state correctly for existing plans on a since-disabled one.
    """
    result = []
    # Include the default plan (no combination selected) only if it is stored
    if None in list_user_plan_combination_ids(user_id):
        payload = load_user_plan(user_id, username, combination_id=None)
        plan = payload.get('plan')
        state = get_plan_state(plan)
        result.append(
            {
                'combination_id': None,
                'combination_name': None,
                'state': state,
                'entries_count': len(plan.get('entries', [])) if plan else 0,
                'night_start': plan.get('night_start') if plan else None,
                'night_end': plan.get('night_end') if plan else None,
                'location_id': plan.get('location_id') if plan else None,
                'location_name': plan.get('location_name') if plan else None,
            }
        )

    known_ids: set[Any] = set()
    for combination in combinations:
        cid = combination.get('id')
        cname = combination.get('name', '')
        is_own = combination.get('is_own', True)
        owner_username = combination.get('owner_username')
        known_ids.add(cid)
        payload = load_user_plan(user_id, username, combination_id=cid)
        plan = payload.get('plan')
        state = get_plan_state(plan)
        result.append(
            {
                'combination_id': cid,
                'combination_name': cname,
                'state': state,
                'entries_count': len(plan.get('entries', [])) if plan else 0,
                'night_start': plan.get('night_start') if plan else None,
                'night_end': plan.get('night_end') if plan else None,
                'location_id': plan.get('location_id') if plan else None,
                'location_name': plan.get('location_name') if plan else None,
                'is_own': is_own,
                'owner_username': owner_username,
                'is_orphaned': False,
                # Disabled/invalid combinations stay visible here (so an existing plan on one
                # still shows correctly instead of looking orphaned) but the frontend picker
                # only offers enabled+valid combinations for *starting a new* plan.
                'is_valid': bool(combination.get('is_valid', True)),
                'is_disabled': bool(combination.get('is_disabled', False)),
            }
        )

    # Detect orphaned plans: plans exist but their combination is no longer accessible
    # (shared combination was removed, unshared by its owner, or deleted)
    for cid in list_user_plan_combination_ids(user_id):
        if cid is None or cid in known_ids:
            continue
        payload = load_user_plan(user_id, username, combination_id=cid)
        plan = payload.get('plan')
        orphaned_name = (plan.get('combination_name') if plan else None) or cid
        state = get_plan_state(plan)
        result.append(
            {
                'combination_id': cid,
                'combination_name': orphaned_name,
                'state': state,
                'entries_count': len(plan.get('entries', [])) if plan else 0,
                'night_start': plan.get('night_start') if plan else None,
                'night_end': plan.get('night_end') if plan else None,
                'is_own': True,
                'owner_username': None,
                'is_orphaned': True,
            }
        )

    return result


# ---------------------------------------------------------------------------
# PDF export
# ---------------------------------------------------------------------------


def generate_plan_pdf(payload: dict[str, Any], metrics: dict[str, Any], i18n_manager: I18nManager) -> io.BytesIO:
    """Render the observation plan as a print-friendly A4 PDF.

    Parameters
    ----------
    payload:      output of :func:`get_plan_with_timeline`
    metrics:      output of ``_compute_plan_fill_metrics`` from app.py
    i18n_manager: :class:`i18n_utils.I18nManager` instance for the request language
    """
    import matplotlib.dates as mdates
    import matplotlib.gridspec as gridspec
    from matplotlib.backends.backend_pdf import PdfPages
    from matplotlib.figure import Figure
    from matplotlib.patches import Rectangle

    plan = payload.get('plan')
    entries = plan.get('entries', []) if plan else []
    # Alttime files are stored per location (v1.2); read the plan's pinned preset
    # (None resolves to the install default, where legacy files were migrated).
    _plan_location_id = plan.get('location_id') if isinstance(plan, dict) else None

    t = i18n_manager.t  # shorthand

    # ── colour palette (high-contrast, print-friendly) ──────────────────────
    PALETTE = [
        '#1565c0',
        '#c62828',
        '#2e7d32',
        '#6a1b9a',
        '#e65100',
        '#00838f',
        '#558b2f',
        '#ad1457',
        '#4527a0',
        '#e65100',
        '#0277bd',
        '#6d4c41',
    ]

    # ── print-friendly colours ───────────────────────────────────────────────
    C_HDR_BG = '#1a1f35'
    C_WHITE = '#ffffff'
    C_TXT_DRK = '#212121'
    C_TXT_MID = '#616161'
    C_GRID = '#e0e0e0'
    C_BAR_BG = '#e0e7ff'
    C_BRAND = '#4e9af1'
    C_CHT_TXT = '#424242'
    C_CHT_GRID = '#eeeeee'
    C_CHT_ZONE = '#e8f5e9'
    C_CHT_ZONE_BORDER = '#66bb6a'
    C_NIGHT_LN = '#37474f'

    # ── helpers ──────────────────────────────────────────────────────────────
    # _load_alttime / _parse_utc / _clip_alttime_series are module-level (shared
    # with the visibility warnings + schedule optimizer above).

    _local_tz: Any = UTC  # updated after alttime_map is loaded

    def _fmt_hm(iso_str: str | None) -> str:
        dt = _parse_utc(iso_str)
        return dt.astimezone(_local_tz).strftime('%H:%M') if dt else '--:--'

    def _fmt_date(iso_str: str | None) -> str:
        dt = _parse_utc(iso_str)
        return dt.strftime('%B %d, %Y') if dt else '?'

    def _fmt_min(minutes: int) -> str:
        m = max(0, int(minutes))
        return f"{m // 60}h{m % 60:02d}"

    # ── load altitude-time JSON files ────────────────────────────────────────
    alttime_map: dict[str, Any] = {}
    for entry in entries:
        af = entry.get('alttime_file')
        if af and payload.get('site_available', True):
            data = _load_alttime(af, _plan_location_id)
            if data:
                alttime_map[entry.get('id')] = data

    # ── resolve local timezone from alttime data (matches browser display) ───
    from zoneinfo import ZoneInfo as _ZoneInfo

    _tz_name = (next(iter(alttime_map.values()), None) or {}).get('timezone') or 'UTC'
    try:
        _local_tz = _ZoneInfo(_tz_name)
    except Exception:
        _local_tz = UTC
        _tz_name = 'UTC'

    # ── shared header / footer ───────────────────────────────────────────────
    def _render_header(ax: Axes, subtitle: str = '') -> None:
        ax.axis('off')
        ax.set_facecolor(C_HDR_BG)
        _pdf_text(
            ax,
            0.015,
            0.5,
            'myastroboard',
            va='center',
            ha='left',
            fontsize=10,
            color=C_BRAND,
            fontweight='bold',
            transform=ax.transAxes,
        )
        title = t('plan_my_night.export_pdf_title') or 'My Observation Plan'
        if subtitle:
            title += f'  -  {subtitle}'
        _pdf_text(
            ax,
            0.5,
            0.5,
            title,
            va='center',
            ha='center',
            fontsize=12,
            color=C_WHITE,
            fontweight='bold',
            transform=ax.transAxes,
        )
        _pdf_text(
            ax,
            0.985,
            0.5,
            'myastroboard.org',
            va='center',
            ha='right',
            fontsize=8,
            color='#8898cc',
            transform=ax.transAxes,
        )

    def _render_footer(ax: Axes) -> None:
        ax.axis('off')
        ax.set_facecolor(C_HDR_BG)
        _pdf_text(
            ax,
            0.5,
            0.5,
            # The signature of the project, whatever name the instance goes by
            f"myastroboard.org  -  {t('common.title_html').replace('{app_name}', 'MyAstroBoard') or 'MyAstroBoard'}",
            va='center',
            ha='center',
            fontsize=7.5,
            color='#6a7a99',
            transform=ax.transAxes,
        )

    # ── column layout ────────────────────────────────────────────────────────
    COL_X = [0.00, 0.38, 0.54, 0.66, 0.80]
    COL_H = [
        t('plan_my_night.export_pdf_col_target') or 'Target',
        t('plan_my_night.export_pdf_slot') or 'Slot',
        t('plan_my_night.export_pdf_duration') or 'Duration',
        t('plan_my_night.export_pdf_type') or 'Type',
        t('plan_my_night.export_pdf_constellation') or 'Constellation',
    ]

    def _render_col_headers(ax: Axes, y: float) -> float:
        for cx, cl in zip(COL_X, COL_H, strict=False):
            _pdf_text(
                ax,
                cx,
                y,
                cl,
                va='top',
                ha='left',
                fontsize=7,
                color=C_TXT_MID,
                fontweight='bold',
                transform=ax.transAxes,
            )
        y -= 0.013
        ax.plot([0.0, 1.0], [y + 0.005, y + 0.005], color=C_GRID, lw=0.7, transform=ax.transAxes)
        return y - 0.004

    ROW_H = 0.030  # compact fixed row height

    def _render_entry_row(ax: Axes, abs_idx: int, entry: dict[str, Any], y: float) -> None:
        color = PALETTE[abs_idx % len(PALETTE)]
        done = bool(entry.get('done'))
        name = (entry.get('name') or entry.get('target_name') or '?')[:26]
        cat = entry.get('catalogue') or ''
        ts = _fmt_hm(entry.get('timeline_start'))
        te = _fmt_hm(entry.get('timeline_end'))
        dur = entry.get('planned_duration') or '--:--'
        typ = (entry.get('type') or '')[:16]
        const = (entry.get('constellation') or '')[:13]

        row_bg = '#f5f7fc' if abs_idx % 2 == 0 else C_WHITE
        ax.add_patch(
            Rectangle((0.0, y - ROW_H), 1.0, ROW_H, transform=ax.transAxes, facecolor=row_bg, edgecolor='none')
        )
        mid_y = y - ROW_H / 2
        ax.plot(0.007, mid_y, 'o', color=color, markersize=4.5, transform=ax.transAxes, zorder=5)

        check = '✓' if done else '○'
        name_txt = f"{abs_idx + 1}. {check}  {name}"
        if cat:
            name_txt += f' ({cat})'
        _pdf_text(
            ax,
            0.018,
            mid_y,
            name_txt,
            va='center',
            ha='left',
            fontsize=7.5,
            color=C_TXT_MID if done else C_TXT_DRK,
            fontstyle='italic' if done else 'normal',
            transform=ax.transAxes,
        )
        _pdf_text(
            ax,
            COL_X[1],
            mid_y,
            f"{ts}→{te}",
            va='center',
            ha='left',
            fontsize=7.5,
            color=C_TXT_DRK,
            transform=ax.transAxes,
        )
        _pdf_text(
            ax, COL_X[2], mid_y, dur, va='center', ha='left', fontsize=7.5, color=C_TXT_DRK, transform=ax.transAxes
        )
        _pdf_text(ax, COL_X[3], mid_y, typ, va='center', ha='left', fontsize=7, color=C_TXT_DRK, transform=ax.transAxes)
        _pdf_text(
            ax, COL_X[4], mid_y, const, va='center', ha='left', fontsize=7, color=C_TXT_DRK, transform=ax.transAxes
        )

        # v1.4 meridian-flip marker: only drawn when the flip lands within (early/mid) or
        # right after this entry's slot, so an unattended session can spot it at a glance.
        flip = entry.get('meridian_flip') or {}
        flip_state = flip.get('state')
        if flip_state in ('early', 'mid', 'after'):
            flip_color = {'early': '#c0392b', 'mid': '#e67e22'}.get(flip_state, C_TXT_MID)
            _pdf_text(
                ax,
                0.995,
                mid_y,
                f"⚑ {_fmt_hm(flip.get('flip_time'))}",
                va='center',
                ha='right',
                fontsize=6.5,
                color=flip_color,
                transform=ax.transAxes,
            )

    def _setup_list_ax(ax: Axes) -> None:
        ax.set_facecolor(C_WHITE)
        ax.axis('off')
        ax.set_xlim(0, 1)
        ax.set_ylim(0, 1)

    # ── build PDF pages ──────────────────────────────────────────────────────
    buffer = io.BytesIO()
    MAX_P1 = 10
    PER_PAGE = 28

    with PdfPages(buffer) as pdf:
        # ─── PAGE 1 ─────────────────────────────────────────────────────────
        fig = Figure(figsize=(8.27, 11.69))
        fig.patch.set_facecolor(C_WHITE)

        # rows: header | info | chart | spacer | list | footer
        gs = gridspec.GridSpec(
            6,
            1,
            figure=fig,
            height_ratios=[0.065, 0.095, 0.355, 0.015, 0.445, 0.025],
            hspace=0.01,
            left=0.10,
            right=0.90,
            top=0.985,
            bottom=0.015,
        )

        _render_header(fig.add_subplot(gs[0]))

        # info panel
        ax_info = fig.add_subplot(gs[1])
        ax_info.set_facecolor('#f4f6fb')
        ax_info.axis('off')
        ax_info.set_xlim(0, 1)
        ax_info.set_ylim(0, 1)

        if not plan:
            _pdf_text(
                ax_info,
                0.5,
                0.55,
                t('plan_my_night.export_pdf_no_plan') or 'No plan available.',
                va='center',
                ha='center',
                fontsize=11,
                color=C_TXT_MID,
                transform=ax_info.transAxes,
            )
        else:
            date_str = _fmt_date(plan.get('night_start'))
            ns_str = _fmt_hm(plan.get('night_start'))
            ne_str = _fmt_hm(plan.get('night_end'))
            combo_label = text_or_empty(plan.get('combination_name'), 60).strip()
            n_tgts = len(entries)
            fill_pct = metrics.get('fill_percent', 0.0)
            planned = _fmt_min(metrics.get('planned_minutes', 0))
            night_d = _fmt_min(metrics.get('night_minutes', 0))
            delay = int(plan.get('start_delay_minutes') or 0)
            delay_s = f'  (+{delay} min)' if delay else ''

            _pdf_text(
                ax_info,
                0.01,
                0.88,
                f"{t('plan_my_night.export_pdf_date') or 'Date'}:  {date_str}",
                va='top',
                ha='left',
                fontsize=9.5,
                color=C_TXT_DRK,
                transform=ax_info.transAxes,
            )
            if combo_label:
                _pdf_text(
                    ax_info,
                    0.50,
                    0.88,
                    f"{t('plan_my_night.export_pdf_combination') or 'Equipment'}:  {combo_label}",
                    va='top',
                    ha='left',
                    fontsize=9.5,
                    color=C_TXT_DRK,
                    transform=ax_info.transAxes,
                )
            _pdf_text(
                ax_info,
                0.01,
                0.58,
                f"{t('plan_my_night.export_pdf_night_window') or 'Night window'}:  {ns_str} → {ne_str}{delay_s}",
                va='top',
                ha='left',
                fontsize=9.5,
                color=C_TXT_DRK,
                transform=ax_info.transAxes,
            )
            _pdf_text(
                ax_info,
                0.50,
                0.58,
                f"{t('plan_my_night.export_pdf_targets') or 'Targets'}:  {n_tgts}",
                va='top',
                ha='left',
                fontsize=9.5,
                color=C_TXT_DRK,
                transform=ax_info.transAxes,
            )

            bx, by, bw, bh = 0.01, 0.07, 0.98, 0.20
            fill_w = min(1.0, fill_pct / 100.0) * bw
            bar_color = C_BRAND if fill_pct <= 100 else '#e53935'
            ax_info.add_patch(
                Rectangle((bx, by), bw, bh, transform=ax_info.transAxes, facecolor=C_BAR_BG, edgecolor='none')
            )
            if fill_w > 0.01:
                ax_info.add_patch(
                    Rectangle((bx, by), fill_w, bh, transform=ax_info.transAxes, facecolor=bar_color, edgecolor='none')
                )
            overflow = metrics.get('overflow_minutes', 0)
            cov_lbl = (
                f"{t('plan_my_night.export_pdf_planned_coverage') or 'Coverage'}:"
                f"  {fill_pct:.0f}%   ({planned} / {night_d})"
            )
            if overflow > 0:
                cov_lbl += f"   {t('plan_my_night.export_pdf_overflow') or 'Overflow'}: +{_fmt_min(overflow)}"
            _pdf_text(
                ax_info,
                bx + bw / 2,
                by + bh / 2,
                cov_lbl,
                va='center',
                ha='center',
                fontsize=8.5,
                color=C_WHITE if fill_pct > 12 else C_TXT_DRK,
                fontweight='bold',
                transform=ax_info.transAxes,
            )

        # altitude-time chart
        ax_chart = fig.add_subplot(gs[2])
        ax_chart.set_facecolor(C_WHITE)
        for spine in ax_chart.spines.values():
            spine.set_edgecolor(C_GRID)
            spine.set_linewidth(0.7)

        chart_ok = False
        if plan and alttime_map:
            ns_dt = _parse_utc(plan.get('night_start'))
            ne_dt = _parse_utc(plan.get('night_end'))

            if ns_dt and ne_dt:
                chart_ok = True
                first_data = next(iter(alttime_map.values()), {})
                alt_min = first_data.get('altitude_constraint_min', 30)
                alt_max = first_data.get('altitude_constraint_max', 80)

                ax_chart.axhspan(alt_min, alt_max, color=C_CHT_ZONE, alpha=0.8, zorder=1)
                ax_chart.axhline(y=alt_min, color=C_CHT_ZONE_BORDER, lw=0.8, ls='--', alpha=0.8, zorder=2)
                ax_chart.axhline(y=alt_max, color=C_CHT_ZONE_BORDER, lw=0.8, ls='--', alpha=0.8, zorder=2)

                for i, entry in enumerate(entries):
                    eid = entry.get('id')
                    adata = alttime_map.get(eid)
                    if not adata:
                        continue
                    color = PALETTE[i % len(PALETTE)]
                    t_start = _parse_utc(entry.get('timeline_start'))
                    t_end = _parse_utc(entry.get('timeline_end'))
                    if not t_start or not t_end:
                        continue
                    t_end = min(t_end, ne_dt)  # cap at night end, mirrors JS Math.min(rawEndMs, nightEndMs)
                    if t_end <= t_start:
                        continue

                    xs, ys = _clip_alttime_series(
                        adata.get('times_utc', []),
                        adata.get('altitudes', []),
                        t_start,
                        t_end,
                    )
                    if not xs:
                        continue

                    ax_chart.plot(xs, ys, color=color, lw=1.8, zorder=4)
                    ax_chart.fill_between(xs, 0, ys, color=color, alpha=0.07, zorder=3)

                    peak_idx = ys.index(max(ys))
                    peak_alt = ys[peak_idx]
                    label = (entry.get('name') or entry.get('target_name') or '')[:14]
                    # Near the top of the frame there is no room above the curve (and the
                    # info panel sits just above), so drop the label below the peak there.
                    label_below = peak_alt > 78.0
                    ax_chart.annotate(
                        label,
                        parse_math=False,
                        xy=(xs[peak_idx], peak_alt),
                        xytext=(0, -7 if label_below else 5),
                        textcoords='offset points',
                        fontsize=6.5,
                        color=color,
                        fontweight='bold',
                        ha='center',
                        va='top' if label_below else 'bottom',
                        zorder=7,
                        clip_on=True,
                        bbox=dict(
                            boxstyle='round,pad=0.18', facecolor=C_WHITE, edgecolor=color, linewidth=0.4, alpha=0.9
                        ),
                    )

                ns_num = float(mdates.date2num(ns_dt))
                ne_num = float(mdates.date2num(ne_dt))
                ax_chart.axvline(x=ns_num, color=C_NIGHT_LN, lw=0.8, zorder=5)
                ax_chart.axvline(x=ne_num, color=C_NIGHT_LN, lw=0.8, zorder=5)
                ax_chart.set_xlim(ns_num, ne_num)
                ax_chart.set_ylim(0, 90)
                ax_chart.xaxis.set_major_formatter(mdates.DateFormatter('%H:%M', tz=_local_tz))
                ax_chart.xaxis.set_major_locator(mdates.HourLocator(interval=1, tz=_local_tz))
                ax_chart.tick_params(colors=C_CHT_TXT, labelsize=7.5)
                ax_chart.tick_params(axis='x', colors=C_CHT_TXT)
                ax_chart.tick_params(axis='y', colors=C_CHT_TXT)
                ax_chart.set_ylabel(
                    t('skytonight.altitude_time_y_axis') or 'Altitude (°)',
                    color=C_CHT_TXT,
                    fontsize=8,
                )
                ax_chart.set_xlabel(
                    f"{t('skytonight.altitude_time_x_axis') or 'Time'} ({_tz_name})",
                    color=C_CHT_TXT,
                    fontsize=8,
                )
                ax_chart.yaxis.label.set_color(C_CHT_TXT)
                ax_chart.xaxis.label.set_color(C_CHT_TXT)
                ax_chart.grid(True, color=C_CHT_GRID, lw=0.5)
                # title inside axes area - no risk of overlapping adjacent panels
                _pdf_text(
                    ax_chart,
                    0.01,
                    0.97,
                    t('skytonight.altitude_time_title') or 'Altitude vs Time',
                    va='top',
                    ha='left',
                    fontsize=8,
                    color=C_TXT_MID,
                    fontstyle='italic',
                    transform=ax_chart.transAxes,
                    zorder=7,
                )

        if not chart_ok:
            ax_chart.axis('off')
            _pdf_text(
                ax_chart,
                0.5,
                0.5,
                (t('skytonight.altitude_time_title') or 'Altitude vs Time')
                + '\n'
                + (t('skytonight.altitude_time_load_error') or 'No data available'),
                va='center',
                ha='center',
                fontsize=9,
                color=C_TXT_MID,
                linespacing=1.7,
                transform=ax_chart.transAxes,
            )

        # explicit spacer between chart and target list
        fig.add_subplot(gs[3]).axis('off')

        # target list
        ax_list = fig.add_subplot(gs[4])
        _setup_list_ax(ax_list)

        if not entries:
            _pdf_text(
                ax_list,
                0.5,
                0.55,
                t('plan_my_night.export_pdf_no_plan') or 'No targets.',
                va='center',
                ha='center',
                fontsize=10,
                color=C_TXT_MID,
                transform=ax_list.transAxes,
            )
        else:
            y = 0.975
            _pdf_text(
                ax_list,
                0.0,
                y,
                t('plan_my_night.export_pdf_section_targets') or 'Planned targets',
                va='top',
                ha='left',
                fontsize=9,
                color=C_TXT_DRK,
                fontweight='bold',
                transform=ax_list.transAxes,
            )
            y -= 0.032
            y = _render_col_headers(ax_list, y)

            for idx, entry in enumerate(entries[:MAX_P1]):
                _render_entry_row(ax_list, idx, entry, y)
                y -= ROW_H

            if len(entries) > MAX_P1:
                _pdf_text(
                    ax_list,
                    0.5,
                    0.005,
                    f'+ {len(entries) - MAX_P1} targets continued on next page',
                    va='bottom',
                    ha='center',
                    fontsize=7,
                    color=C_TXT_MID,
                    transform=ax_list.transAxes,
                )

        _render_footer(fig.add_subplot(gs[5]))
        pdf.savefig(fig)

        # ─── OVERFLOW PAGES ──────────────────────────────────────────────────
        if entries and len(entries) > MAX_P1:
            remaining = entries[MAX_P1:]
            chunks = [remaining[i : i + PER_PAGE] for i in range(0, len(remaining), PER_PAGE)]

            for chunk_idx, chunk in enumerate(chunks):
                fig2 = Figure(figsize=(8.27, 11.69))
                fig2.patch.set_facecolor(C_WHITE)
                gs2 = gridspec.GridSpec(
                    3,
                    1,
                    figure=fig2,
                    height_ratios=[0.065, 0.910, 0.025],
                    hspace=0.01,
                    left=0.10,
                    right=0.90,
                    top=0.985,
                    bottom=0.015,
                )
                _render_header(fig2.add_subplot(gs2[0]), subtitle=f'Page {chunk_idx + 2}')

                ax_t = fig2.add_subplot(gs2[1])
                _setup_list_ax(ax_t)
                y = 0.990
                y = _render_col_headers(ax_t, y)
                for i, entry in enumerate(chunk):
                    abs_idx = MAX_P1 + chunk_idx * PER_PAGE + i
                    _render_entry_row(ax_t, abs_idx, entry, y)
                    y -= ROW_H

                _render_footer(fig2.add_subplot(gs2[2]))
                pdf.savefig(fig2)

    buffer.seek(0)
    return buffer
