"""
Server-side cache management with TTL-based expiration and config change detection.
All cache management is handled server-side only.

Multi-location model (v1.2)
---------------------------
Caches are split into two buckets:

- **Location-scoped** caches (moon/sun/eclipses/horizon/sidereal/planetary/
  phenomena/solar-system/aurora/ISS/CSS passes/seeing/weather/best-window):
  one slot per location preset, keyed by the preset's immutable ``id``.
  On-disk keys in ``astro_cache.json`` are ``"<name>:<location_id>"``.
  Access them via :func:`get_location_cache_entry`, :func:`load_location_cache`
  and :func:`update_location_cache` - never via module-level singletons.

- **Global** caches (spaceflight, IERS, version check, AllSky connector):
  the external data does not vary by observer location; they keep the legacy
  single-slot module-level shape and plain on-disk keys.

Editing one preset's coordinates invalidates only that preset's caches
(:func:`reset_caches_for_location`), not the whole install. Each slot also keeps the
site it was computed for (its *signature*): a payload of the previous position, still in
another worker's memory or finished by a refresh that was running, is never served.
"""

import json
import os
import sys
import time
import uuid
from collections.abc import Callable
from contextlib import contextmanager, suppress
from datetime import UTC, datetime
from typing import Any

# The two AllSky cache TTLs are the connector's own, declared on its class.
# connectors/ imports nothing from cache/, so this edge closes no cycle.
from connectors.allsky_connector import AllSkyConnector
from utils.app_settings import get_tns_contact_name
from utils.constants import (
    CACHE_TTL_ASTRO_WEATHER,
    CACHE_TTL_AURORA,
    CACHE_TTL_BEST_WINDOW,
    CACHE_TTL_CSS_PASSES,
    CACHE_TTL_DARK_WINDOW,
    CACHE_TTL_HORIZON_GRAPH,
    CACHE_TTL_IERS,
    CACHE_TTL_ISS_PASSES,
    CACHE_TTL_LUNAR_ECLIPSE,
    CACHE_TTL_MOON_PLANNER,
    CACHE_TTL_MOON_REPORT,
    CACHE_TTL_PLANETARY_EVENTS,
    CACHE_TTL_PLANETS_TONIGHT,
    CACHE_TTL_SEEING_FORECAST,
    CACHE_TTL_SIDEREAL_TIME,
    CACHE_TTL_SOLAR_ECLIPSE,
    CACHE_TTL_SOLAR_SYSTEM_EVENTS,
    CACHE_TTL_SPACEFLIGHT_ASTRONAUTS,
    CACHE_TTL_SPACEFLIGHT_EVENTS,
    CACHE_TTL_SPACEFLIGHT_LAUNCHES,
    CACHE_TTL_SPECIAL_PHENOMENA,
    CACHE_TTL_SUN_REPORT,
    CACHE_TTL_TRANSIENTS,
    CACHE_TTL_WEEK_OUTLOOK,
    DATA_DIR_CACHE,
    WEATHER_CACHE_TTL,
)
from utils.file_lock import interprocess_lock

# Windows-compatible file locking
if sys.platform == "win32":
    import msvcrt

    def _msvcrt_lock(fileno: int):
        """Acquire a 1-byte msvcrt lock, retrying past the default ~10s deadlock timeout.

        msvcrt.locking(LK_LOCK) raises OSError after ~10 blocked seconds; under brief
        contention between gunicorn workers that is a false failure rather than a real
        deadlock, so we retry a few times before giving up.
        """
        attempts = 6
        for attempt in range(attempts):  # pragma: no branch - attempts is a fixed positive literal, always ≥1 iteration
            try:
                msvcrt.locking(fileno, msvcrt.LK_LOCK, 1)
                return
            except OSError:
                if attempt == attempts - 1:
                    raise
                time.sleep(0.2)

else:  # pragma: no cover - import-time platform choice; the flock calls are tested
    import fcntl

# ---------------------------------------------------------------------------
# Location-scoped cache registry
# ---------------------------------------------------------------------------

# Single source of truth: every location-scoped cache name and its TTL.
LOCATION_SCOPED_CACHE_TTLS = {
    "moon_report": CACHE_TTL_MOON_REPORT,
    "dark_window": CACHE_TTL_DARK_WINDOW,
    "moon_planner": CACHE_TTL_MOON_PLANNER,
    "sun_report": CACHE_TTL_SUN_REPORT,
    "best_window_strict": CACHE_TTL_BEST_WINDOW,
    "best_window_practical": CACHE_TTL_BEST_WINDOW,
    "best_window_illumination": CACHE_TTL_BEST_WINDOW,
    "solar_eclipse": CACHE_TTL_SOLAR_ECLIPSE,
    "lunar_eclipse": CACHE_TTL_LUNAR_ECLIPSE,
    "horizon_graph": CACHE_TTL_HORIZON_GRAPH,
    "aurora": CACHE_TTL_AURORA,
    "iss_passes": CACHE_TTL_ISS_PASSES,
    "css_passes": CACHE_TTL_CSS_PASSES,
    "planetary_events": CACHE_TTL_PLANETARY_EVENTS,
    "special_phenomena": CACHE_TTL_SPECIAL_PHENOMENA,
    "solar_system_events": CACHE_TTL_SOLAR_SYSTEM_EVENTS,
    "sidereal_time": CACHE_TTL_SIDEREAL_TIME,
    "seeing_forecast": CACHE_TTL_SEEING_FORECAST,
    "planets_tonight": CACHE_TTL_PLANETS_TONIGHT,
    "weather_forecast": WEATHER_CACHE_TTL,
    "astro_weather": CACHE_TTL_ASTRO_WEATHER,
    "week_outlook": CACHE_TTL_WEEK_OUTLOOK,
}

# Names checked by is_astronomical_cache_ready() - the Open-Meteo-backed caches are
# intentionally excluded (an outage of that service must not hold the whole dashboard back).
_LIVE_FETCH_LOCATION_CACHES = frozenset({"weather_forecast", "astro_weather", "week_outlook"})
_READINESS_LOCATION_CACHES = tuple(n for n in LOCATION_SCOPED_CACHE_TTLS if n not in _LIVE_FETCH_LOCATION_CACHES)

# name -> {location_id -> {"timestamp": float, "data": Any, "signature": dict (when known)}}
_location_caches = {name: {} for name in LOCATION_SCOPED_CACHE_TTLS}

# Global caches (external data does not vary by observer location)
_spaceflight_launches_cache = {"timestamp": 0, "data": None}
_spaceflight_astronauts_cache = {"timestamp": 0, "data": None}
_spaceflight_events_cache = {"timestamp": 0, "data": None}

# New supernovae and novae (skytonight/transients.py)
_transients_cache: dict[str, Any] = {"timestamp": 0, "data": None}

# IERS-A Earth-orientation data cache (managed by scheduler, long TTL)
_iers_cache = {"timestamp": 0, "data": None}

# Version update check cache (separate TTL)
_version_update_cache = {"timestamp": 0, "data": None}

# Connector caches
_allsky_health_cache = {"timestamp": 0, "data": None}

_GLOBAL_SHARED_CACHES = {
    "spaceflight_launches": _spaceflight_launches_cache,
    "spaceflight_astronauts": _spaceflight_astronauts_cache,
    "spaceflight_events": _spaceflight_events_cache,
    "iers": _iers_cache,
    "transients": _transients_cache,
}

# Track the last known location signatures to detect changes, keyed by
# location preset id (legacy single-location callers use the __legacy__ slot).
# Loaded from disk to survive restarts.
_LOCATION_CACHE_FILE = os.path.join(DATA_DIR_CACHE, 'location_cache.json')
_LEGACY_SIGNATURE_KEY = "__legacy__"
_last_known_location_signatures = {}
# mtime of the file content currently held in _last_known_location_signatures
_location_signatures_mtime_ns = None

# Shared cache file (cross-worker)
# Note: _cache_initialization_in_progress is now stored in the shared cache file
# to ensure visibility across all gunicorn worker processes
_SHARED_CACHE_FILE = os.path.join(DATA_DIR_CACHE, "astro_cache.json")
_SHARED_CACHE_LOCK = os.path.join(DATA_DIR_CACHE, "astro_cache.lock")
# Shared-cache key of the cross-process "first cache update done" marker
_INITIAL_UPDATE_KEY = "_cache_initial_update"


def _ensure_data_dir():
    """Ensure DATA_DIR exists before file operations"""
    os.makedirs(DATA_DIR_CACHE, exist_ok=True)


@contextmanager
def _cache_file_read_lock():
    """Cross-platform SHARED lock - multiple concurrent readers allowed."""
    _ensure_data_dir()
    lock_file = open(_SHARED_CACHE_LOCK, "a+")
    try:
        if sys.platform == "win32":
            # msvcrt has no native shared lock; fall back to exclusive on Windows.
            _msvcrt_lock(lock_file.fileno())
        else:
            fcntl.flock(lock_file.fileno(), fcntl.LOCK_SH)
        yield
    finally:
        try:
            if sys.platform == "win32":
                msvcrt.locking(lock_file.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)
        finally:
            lock_file.close()


@contextmanager
def _cache_file_write_lock():
    """Cross-platform EXCLUSIVE lock - for writes only."""
    _ensure_data_dir()
    lock_file = open(_SHARED_CACHE_LOCK, "a+")
    try:
        if sys.platform == "win32":
            _msvcrt_lock(lock_file.fileno())
        else:
            fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX)
        yield
    finally:
        try:
            if sys.platform == "win32":
                msvcrt.locking(lock_file.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)
        finally:
            lock_file.close()


# Keep the old name as an alias so any external callers are unaffected.
_cache_file_lock = _cache_file_write_lock


def _read_shared_cache() -> dict[str, Any]:
    """Read shared cache file safely"""
    _ensure_data_dir()
    if not os.path.exists(_SHARED_CACHE_FILE):
        return {}
    try:
        with open(_SHARED_CACHE_FILE, encoding="utf-8") as f:
            return json.load(f) or {}
    except Exception:
        # If file is corrupted, ignore and treat as empty
        return {}


def _write_shared_cache(shared_cache: dict[str, Any]):
    """Write the shared cache file atomically (temp file + os.replace).

    Writers hold the exclusive lock, but an unlocked reader (e.g. get_cache_metrics)
    must never observe a half-written file, so the finished file is swapped in
    atomically instead of being truncated and rewritten in place.
    """
    _ensure_data_dir()
    tmp_path = f"{_SHARED_CACHE_FILE}.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp"
    try:
        # A text from an online service may hold half a character (a lone surrogate), which no file
        # can: it becomes "?" instead of failing the write of every cache
        with open(tmp_path, "w", encoding="utf-8", errors="replace") as f:
            json.dump(shared_cache, f, indent=2, ensure_ascii=False)
        os.replace(tmp_path, _SHARED_CACHE_FILE)
    except BaseException:
        with suppress(OSError):
            os.remove(tmp_path)
        raise


def update_shared_cache_entry(key: str, data: Any, timestamp: float, signature: dict[str, Any] | None = None):
    """Update a single shared cache entry (``signature``: the site a location payload was computed for)"""
    entry = {"timestamp": timestamp, "data": data}
    if signature is not None:
        entry["signature"] = signature
    with _cache_file_lock():
        shared_cache = _read_shared_cache()
        shared_cache[key] = entry
        _write_shared_cache(shared_cache)


def load_shared_cache_entry(key: str) -> dict[str, Any] | None:
    """Load a single cache entry from shared cache"""
    with _cache_file_read_lock():
        shared_cache = _read_shared_cache()
        entry = shared_cache.get(key)
        if not isinstance(entry, dict):
            return None
        if "timestamp" not in entry or "data" not in entry:
            return None
        return entry


def sync_cache_from_shared(key: str, cache_entry: dict[str, Any]):
    """Sync in-memory cache entry from shared cache file"""
    entry = load_shared_cache_entry(key)
    if not entry or entry.get("data") is None:
        return False
    cache_entry["data"] = entry.get("data")
    cache_entry["timestamp"] = entry.get("timestamp", 0)
    return True


def get_version_update_cache_entry() -> dict[str, Any]:
    """Return the mutable cache entry used by version checker."""
    return _version_update_cache


# ---------------------------------------------------------------------------
# Location-scoped cache accessors
# ---------------------------------------------------------------------------


def location_cache_key(name: str, location_id: str | None):
    """On-disk shared-cache key for a (cache name, location preset id) pair."""
    return f"{name}:{location_id}"


def get_location_cache_entry(name: str, location_id: str | None) -> dict[str, Any]:
    """Return the mutable in-memory entry for (name, location), creating it if needed.

    An entry computed for a position the preset no longer has is replaced by an empty one.
    """
    if name not in _location_caches:
        raise KeyError(f"Unknown location-scoped cache: {name}")
    slots = _location_caches[name]
    entry = slots.get(location_id)
    if entry is None or _is_outdated_signature(location_id, entry.get("signature")):
        entry = {"timestamp": 0, "data": None}
        slots[location_id] = entry
    return entry


def _fill_location_entry(
    entry: dict[str, Any], data: Any, timestamp: float, signature: dict[str, Any] | None
) -> dict[str, Any]:
    """Put a payload in an in-memory entry, with the site it was computed for when it is known."""
    entry["data"] = data
    entry["timestamp"] = timestamp
    if signature is None:
        entry.pop("signature", None)
    else:
        entry["signature"] = signature
    return entry


def load_location_cache(name: str, location_id: str | None) -> dict[str, Any]:
    """Return the (name, location) entry, syncing from the shared file when the
    in-memory copy is empty or older than the persisted one."""
    entry = get_location_cache_entry(name, location_id)
    shared = load_shared_cache_entry(location_cache_key(name, location_id))
    if (
        shared
        and shared.get("data") is not None
        and shared.get("timestamp", 0) >= entry["timestamp"]
        and not _is_outdated_signature(location_id, shared.get("signature"))
    ):
        _fill_location_entry(entry, shared["data"], shared.get("timestamp", 0), shared.get("signature"))
    return entry


def update_location_cache(
    name: str,
    location_id: str,
    data: Any,
    timestamp: float | None = None,
    location: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Write a (name, location) cache entry to memory and to the shared file.

    ``location`` is the preset the payload was computed from. When the preset has moved
    since (a refresh can take minutes), the payload describes its previous position and is
    dropped; the next refresh cycle computes the new one.
    """
    entry = get_location_cache_entry(name, location_id)
    signature = get_current_location_signature(location)
    if _is_outdated_signature(location_id, signature):
        return entry
    _fill_location_entry(entry, data, timestamp if timestamp is not None else time.time(), signature)
    update_shared_cache_entry(location_cache_key(name, location_id), data, entry["timestamp"], signature)
    return entry


def reset_caches_for_location(location_id: str):
    """Invalidate every location-scoped cache slot for one preset only.

    Called when a preset's coordinates/timezone change - other presets' caches
    are untouched (this replaces the pre-v1.2 wipe-everything behavior).
    """
    for name in _location_caches:
        _location_caches[name][location_id] = {"timestamp": 0, "data": None}
    with _cache_file_write_lock():
        shared = _read_shared_cache()
        removed = [key for key in shared if isinstance(key, str) and key.endswith(f":{location_id}")]
        for key in removed:
            del shared[key]
        _write_shared_cache(shared)


def drop_location_caches(location_id: str):
    """Remove all cache slots, execution metrics and the tracked signature for a deleted preset."""
    for name in _location_caches:
        _location_caches[name].pop(location_id, None)
    with _cache_file_write_lock():
        shared = _read_shared_cache()
        removed = [key for key in shared if isinstance(key, str) and key.endswith(f":{location_id}")]
        for key in removed:
            del shared[key]
        _drop_metrics(shared, lambda metric_location_id: metric_location_id == location_id)
        _write_shared_cache(shared)
    remove_location_signature(location_id)


def _metric_location_id(label: str, metric: Any) -> str | None:
    """The preset an execution metric belongs to, None for a global job."""
    recorded = metric.get("location_id") if isinstance(metric, dict) else None
    _, separator, suffix = label.partition("@")
    return suffix if separator else recorded


def _drop_metrics(shared: dict[str, Any], is_dropped: Callable[[str], bool]) -> int:
    """Remove the execution metrics of some presets from the shared cache dict; return how many."""
    metrics = shared.get("_cache_metrics")
    if not isinstance(metrics, dict):
        return 0
    dropped = [
        label
        for label, metric in metrics.items()
        if (location_id := _metric_location_id(label, metric)) is not None and is_dropped(location_id)
    ]
    for label in dropped:
        del metrics[label]
    return len(dropped)


def prune_unknown_locations(known_ids: set[str]) -> int:
    """Remove what the caches still hold about presets that no longer exist; return how many entries.

    A refresh running while a preset is deleted writes its last results after
    :func:`drop_location_caches`; versions up to 1.10.2 also labelled the metrics with the
    preset's name, and kept them after a rename or a deletion.
    """
    for slots in _location_caches.values():
        for location_id in [lid for lid in list(slots) if lid is not None and lid not in known_ids]:
            slots.pop(location_id, None)
    with _cache_file_write_lock():
        shared = _read_shared_cache()
        stale = [
            key
            for key in shared
            if key.partition(":")[0] in LOCATION_SCOPED_CACHE_TTLS
            and ":" in key
            and key.partition(":")[2] not in known_ids
        ]
        for key in stale:
            del shared[key]
        removed = len(stale) + _drop_metrics(shared, lambda location_id: location_id not in known_ids)
        if removed:
            _write_shared_cache(shared)
    return removed


def migrate_legacy_cache_keys(location_id: str):
    """One-time upgrade: move pre-v1.2 global cache keys onto a location id.

    Renames plain keys (e.g. ``"sun_report"``) to ``"sun_report:<id>"`` in the
    shared file so an upgraded install keeps its warm cache instead of
    triggering a full recompute/refetch storm on first boot.
    """
    migrated = 0
    with _cache_file_write_lock():
        shared = _read_shared_cache()
        for name in LOCATION_SCOPED_CACHE_TTLS:
            keyed = location_cache_key(name, location_id)
            if name in shared and keyed not in shared:
                shared[keyed] = shared.pop(name)
                migrated += 1
        if migrated:
            _write_shared_cache(shared)
    return migrated


# ---------------------------------------------------------------------------
# Location signature tracking (per-preset change detection)
# ---------------------------------------------------------------------------


def _load_location_signatures():
    """Load persisted location signatures from disk (migrating the legacy flat shape)."""
    global _last_known_location_signatures, _location_signatures_mtime_ns
    try:
        _ensure_data_dir()
        if os.path.exists(_LOCATION_CACHE_FILE):
            mtime_ns = os.stat(_LOCATION_CACHE_FILE).st_mtime_ns
            with open(_LOCATION_CACHE_FILE) as f:
                loaded = json.load(f)
            _location_signatures_mtime_ns = mtime_ns
            if isinstance(loaded, dict) and "latitude" in loaded:
                # Pre-v1.2 flat single-location signature - keep it under the
                # legacy slot; check_and_handle_config_changes() transfers it
                # onto the migrated preset's id on the first scheduler cycle.
                _last_known_location_signatures = {_LEGACY_SIGNATURE_KEY: loaded}
            elif isinstance(loaded, dict):
                _last_known_location_signatures = loaded
    except Exception:
        # If loading fails, keep the default empty dict
        pass


def _save_location_signatures():
    """Persist location signatures to disk (atomically, so other workers never read a partial file)"""
    global _location_signatures_mtime_ns
    tmp_path = f"{_LOCATION_CACHE_FILE}.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp"
    try:
        _ensure_data_dir()
        with open(tmp_path, 'w') as f:
            json.dump(_last_known_location_signatures, f, indent=2, ensure_ascii=False)
        os.replace(tmp_path, _LOCATION_CACHE_FILE)
        _location_signatures_mtime_ns = os.stat(_LOCATION_CACHE_FILE).st_mtime_ns
    except Exception:
        # Not critical if save fails, just means next restart might trigger false positive
        try:
            if os.path.exists(tmp_path):
                os.remove(tmp_path)
        except OSError:
            pass


def _refresh_location_signatures():
    """Re-read the signatures when another gunicorn worker has rewritten the file.

    Location edits are saved by whichever worker serves the request, while
    change detection runs in the cache scheduler's worker: without this, that
    worker compares against its import-time copy and resets caches again.
    """
    try:
        mtime_ns = os.stat(_LOCATION_CACHE_FILE).st_mtime_ns
    except OSError:
        return
    if mtime_ns != _location_signatures_mtime_ns:
        _load_location_signatures()


@contextmanager
def _location_signatures_write():
    """Read-merge-write the signature file under a cross-process lock."""
    with interprocess_lock(_LOCATION_CACHE_FILE + '.lock'):
        _refresh_location_signatures()
        yield


# Load persisted signatures on module import
_load_location_signatures()


# What a location's results depend on
_SIGNATURE_KEYS = ("latitude", "longitude", "elevation", "timezone")


def get_current_location_signature(location_config: dict[str, Any] | None) -> dict[str, Any] | None:
    """Create a signature of location parameters for change detection"""
    if not location_config:
        return None
    return {key: location_config.get(key) for key in _SIGNATURE_KEYS}


def _signature_slot(location_config: dict[str, Any] | None) -> str:
    """Signature dict key for a location payload: its preset id, or the legacy slot."""
    if isinstance(location_config, dict) and location_config.get("id"):
        return location_config["id"]
    return _LEGACY_SIGNATURE_KEY


def _is_outdated_signature(location_id: str | None, signature: dict[str, Any] | None) -> bool:
    """True when a payload computed for ``signature`` no longer describes the preset's position.

    Unknown on either side (a payload stored without one, a preset not tracked yet) is not
    outdated: the TTL decides.
    """
    if not signature or location_id is None:
        return False
    _refresh_location_signatures()
    tracked = _last_known_location_signatures.get(location_id)
    if not tracked or tracked.get("latitude") is None:
        return False
    return any(tracked.get(key) != signature.get(key) for key in _SIGNATURE_KEYS)


def has_location_changed(new_location_config: dict[str, Any] | None) -> bool:
    """Check if location parameters have changed (per preset id).

    Accepts either a v1.2 preset dict (compared against its own id's stored
    signature) or a legacy flat location dict (compared against the legacy slot).
    """
    current_signature = get_current_location_signature(new_location_config)

    # If current signature is None (invalid config), consider it as changed
    if current_signature is None:
        return True

    _refresh_location_signatures()
    stored = _last_known_location_signatures.get(_signature_slot(new_location_config))

    # If last config was not set, location has "changed" (first time)
    if not stored or stored.get("latitude") is None:
        return True

    return any(stored.get(key) != current_signature[key] for key in _SIGNATURE_KEYS)


def is_location_tracked(location_config: dict[str, Any]):
    """Return True when a signature is already stored for this location."""
    _refresh_location_signatures()
    stored = _last_known_location_signatures.get(_signature_slot(location_config))
    return bool(stored) and stored.get("latitude") is not None


def update_location_config(new_location_config: dict[str, Any] | None):
    """Update the tracked signature for this location and persist to disk"""
    signature = get_current_location_signature(new_location_config)
    if signature:
        with _location_signatures_write():
            _last_known_location_signatures[_signature_slot(new_location_config)] = signature.copy()
            _save_location_signatures()


def remove_location_signature(location_id: str):
    """Forget the tracked signature of a deleted preset."""
    with _location_signatures_write():
        if _last_known_location_signatures.pop(location_id, None) is not None:
            _save_location_signatures()


def pop_legacy_location_signature() -> dict[str, Any] | None:
    """Return and clear the pre-v1.2 flat signature (upgrade path helper)."""
    with _location_signatures_write():
        legacy = _last_known_location_signatures.pop(_LEGACY_SIGNATURE_KEY, None)
        if legacy is not None:
            _save_location_signatures()
    return legacy


def is_cache_valid(cache_entry: dict[str, Any], ttl_seconds: int) -> bool:
    """Check if a cache entry is still valid based on TTL"""
    if not cache_entry or cache_entry["data"] is None:
        return False

    current_time = time.time()
    elapsed = current_time - cache_entry["timestamp"]

    return elapsed < ttl_seconds


def is_cache_valid_for_today(cache_entry: dict[str, Any], ttl_seconds: int, tz_name: str | None = None):
    """Like is_cache_valid, but also invalidates when the calendar day has changed.

    Use this for caches that are computed for 'today' (sun report, horizon graph,
    moon report, etc.) - a 6h TTL would otherwise serve stale day-N data well into
    day N+1 if the cache was last populated late in the evening.

    ``tz_name`` selects the calendar the day boundary is evaluated in. Pass the
    observer location's IANA timezone so the boundary matches the day the data was
    actually computed for; when omitted it falls back to the server's local time
    (legacy behaviour), which can flip a day early/late for far-away observers.
    """
    if not is_cache_valid(cache_entry, ttl_seconds):
        return False
    tz = None
    if tz_name:
        try:
            from zoneinfo import ZoneInfo

            tz = ZoneInfo(tz_name)
        except Exception:
            tz = None  # unknown timezone, fall back to server-local day boundary
    cache_date = datetime.fromtimestamp(cache_entry["timestamp"], tz).date()
    return cache_date == datetime.now(tz).date()


def _default_status_location_ids() -> list[Any]:
    """Location ids the readiness/status checks should cover (lazy config read)."""
    try:
        from utils.repo_config import get_scheduler_locations, load_config

        config = load_config()
        ids = [loc["id"] for loc in get_scheduler_locations(config) if loc.get("id")]
        if ids:
            return ids
    except Exception:
        # Status checks must degrade gracefully when config can't be loaded.
        return []
    return []


def _allsky_job_availability():
    """Whether the AllSky health job can ever actually run (lazy config read).

    Mirrors the exact scheduling gate in cache_updater.fully_initialize_caches: the connector
    enabled with a URL. A job that can never run must not appear in the metrics table - it would
    just sit "stale" forever with no explanation. (Sensor data has no job: it arrives over MQTT.)
    """
    try:
        from utils.repo_config import load_config

        allsky_cfg = load_config().get("connectors", {}).get("allsky", {})
    except Exception:
        return False
    return bool(allsky_cfg.get("enabled") and allsky_cfg.get("url"))


def _sync_all_from_shared() -> dict[str, Any]:
    """Read astro_cache.json ONCE and sync all in-memory caches in a single pass."""
    with _cache_file_read_lock():
        shared = _read_shared_cache()

    for key, cache_entry in _GLOBAL_SHARED_CACHES.items():
        entry = shared.get(key)
        if isinstance(entry, dict) and entry.get("data") is not None:
            cache_entry["data"] = entry["data"]
            cache_entry["timestamp"] = entry.get("timestamp", 0)

    for key, entry in shared.items():
        if not isinstance(key, str) or ":" not in key or not isinstance(entry, dict):
            continue
        name, location_id = key.split(":", 1)
        if name in _location_caches and entry.get("data") is not None:
            slot = get_location_cache_entry(name, location_id)
            signature = entry.get("signature")
            if entry.get("timestamp", 0) >= slot["timestamp"] and not _is_outdated_signature(location_id, signature):
                _fill_location_entry(slot, entry["data"], entry.get("timestamp", 0), signature)
    return shared


def is_astronomical_cache_ready(location_ids: list[Any] | None = None) -> bool:
    """Check if all astronomical caches are valid and ready.

    Covers every location the scheduler keeps warm (or the explicit
    *location_ids*) plus the global spaceflight caches.
    """
    _sync_all_from_shared()
    if location_ids is None:
        location_ids = _default_status_location_ids()
    if not location_ids:
        return False

    for location_id in location_ids:
        for name in _READINESS_LOCATION_CACHES:
            entry = get_location_cache_entry(name, location_id)
            if not is_cache_valid(entry, LOCATION_SCOPED_CACHE_TTLS[name]):
                return False

    return (
        is_cache_valid(_spaceflight_launches_cache, CACHE_TTL_SPACEFLIGHT_LAUNCHES)
        and is_cache_valid(_spaceflight_astronauts_cache, CACHE_TTL_SPACEFLIGHT_ASTRONAUTS)
        and is_cache_valid(_spaceflight_events_cache, CACHE_TTL_SPACEFLIGHT_EVENTS)
    )


def _is_execution_metrics_valid(job_name: str, ttl: int) -> bool:
    """Check cache validity from persisted execution metrics.

    Allsky caches are in-memory only (no shared-file sync), so in multi-worker
    setups the web worker's in-memory timestamp stays at 0 even after the
    scheduler runs.  The execution_metrics written by record_cache_execution()
    are stored in the shared JSON file and are visible to all workers, making
    this the correct source for cross-process validity checks.
    """
    entry = get_cache_metrics().get(job_name, {})
    if not entry.get("last_success"):
        return False
    last_run_str = entry.get("last_run_at")
    if not last_run_str:
        return False
    try:
        dt = datetime.fromisoformat(last_run_str)
        age = (datetime.now(UTC) - dt).total_seconds()
        return age < ttl
    except Exception:
        return False


def get_cache_init_status(location_ids: list[Any] | None = None) -> dict[str, bool]:
    """Get detailed cache initialization status.

    Top-level per-cache booleans reflect the install default location (first id
    of the scheduler set) so the existing Metrics UI keeps its layout; the
    ``locations`` block details every scheduler location.
    """
    shared_cache = _sync_all_from_shared()
    if location_ids is None:
        location_ids = _default_status_location_ids()
    primary_id = location_ids[0] if location_ids else None

    # Read in_progress status from shared cache for cross-worker visibility
    in_progress = False
    current_step = 0
    total_steps = 0
    step_name = ""
    progress_percent = 0

    if "_cache_in_progress" in shared_cache:
        progress_info = shared_cache["_cache_in_progress"]
        in_progress = progress_info.get("status", False)
        current_step = progress_info.get("current_step", 0)
        total_steps = progress_info.get("total_steps", 0)
        step_name = progress_info.get("step_name", "")
        if total_steps > 0:
            progress_percent = int((current_step / total_steps) * 100)

    def _loc_valid(name: str, location_id: str | None) -> bool:
        if location_id is None:
            return False
        return is_cache_valid(get_location_cache_entry(name, location_id), LOCATION_SCOPED_CACHE_TTLS[name])

    allsky_health_available = _allsky_job_availability()
    transients_available = bool(get_tns_contact_name())

    status: dict[str, Any] = {name: _loc_valid(name, primary_id) for name in LOCATION_SCOPED_CACHE_TTLS}
    status.update(
        {
            "spaceflight_launches": is_cache_valid(_spaceflight_launches_cache, CACHE_TTL_SPACEFLIGHT_LAUNCHES),
            "spaceflight_astronauts": is_cache_valid(_spaceflight_astronauts_cache, CACHE_TTL_SPACEFLIGHT_ASTRONAUTS),
            "spaceflight_events": is_cache_valid(_spaceflight_events_cache, CACHE_TTL_SPACEFLIGHT_EVENTS),
            "iers": is_cache_valid(_iers_cache, CACHE_TTL_IERS),
        }
    )
    if allsky_health_available:
        status["allsky_health"] = _is_execution_metrics_valid("allsky_health", AllSkyConnector.HEALTH_CACHE_TTL)
    if transients_available:
        status["transients"] = is_cache_valid(_transients_cache, CACHE_TTL_TRANSIENTS)

    per_location = {
        location_id: {name: _loc_valid(name, location_id) for name in LOCATION_SCOPED_CACHE_TTLS}
        for location_id in location_ids
    }

    status.update(
        {
            "all_ready": is_astronomical_cache_ready(location_ids) if location_ids else False,
            "locations": per_location,
            "in_progress": in_progress,
            "current_step": current_step,
            "total_steps": total_steps,
            "step_name": step_name,
            "progress_percent": progress_percent,
            "ttls": {
                # best_window has no entry of its own: LOCATION_SCOPED_CACHE_TTLS
                # already covers it as 3 separate rows (strict/practical/
                # illumination) - one Astropy night-scan computes all three, but
                # each has its own cache slot and its own staleness.
                **{name: ttl for name, ttl in LOCATION_SCOPED_CACHE_TTLS.items()},
                "dark_window": CACHE_TTL_DARK_WINDOW,
                "spaceflight_launches": CACHE_TTL_SPACEFLIGHT_LAUNCHES,
                "spaceflight_astronauts": CACHE_TTL_SPACEFLIGHT_ASTRONAUTS,
                "spaceflight_events": CACHE_TTL_SPACEFLIGHT_EVENTS,
                "iers": CACHE_TTL_IERS,
                # Jobs that can never run (connector/module not configured)
                # must not appear in the metrics table as permanently "stale".
                **({"allsky_health": AllSkyConnector.HEALTH_CACHE_TTL} if allsky_health_available else {}),
                **({"transients": CACHE_TTL_TRANSIENTS} if transients_available else {}),
            },
            "execution_metrics": get_cache_metrics(),
        }
    )
    return status


def set_cache_initialization_in_progress(value: bool, current_step: int = 0, total_steps: int = 0, step_name: str = ""):
    """Set the cache initialization progress flag in shared cache for cross-worker visibility"""
    with _cache_file_write_lock():
        shared_cache = _read_shared_cache()
        shared_cache["_cache_in_progress"] = {
            "status": value,
            "timestamp": time.time(),
            "current_step": current_step,
            "total_steps": total_steps,
            "step_name": step_name,
        }
        _write_shared_cache(shared_cache)


def set_initial_cache_update_complete(complete: bool) -> None:
    """Record in the shared cache whether the running cache scheduler finished its first update.

    The cache scheduler runs in one worker process and the SkyTonight scheduler may run in
    another, so its in-process ``cache_ready_event`` is invisible there: this marker is what
    the other workers read. The scheduler clears it when it takes its lock (a marker left by
    a previous container run must not count) and sets it after its first update.
    """
    with _cache_file_write_lock():
        shared_cache = _read_shared_cache()
        shared_cache[_INITIAL_UPDATE_KEY] = {
            "complete": complete,
            "pid": os.getpid(),
            "timestamp": time.time(),
        }
        _write_shared_cache(shared_cache)


def is_initial_cache_update_complete() -> bool:
    """True once the running cache scheduler, in any worker process, finished its first update."""
    with _cache_file_read_lock():
        shared_cache = _read_shared_cache()
    entry = shared_cache.get(_INITIAL_UPDATE_KEY)
    return isinstance(entry, dict) and entry.get("complete") is True


def record_cache_execution(job_name: str, duration_seconds: float, success: bool, location_id: str | None = None):
    """Persist per-job execution timing and result to shared cache for metrics reporting.

    ``job_name`` is the job label used across the scheduler and metrics UI: the job, or
    ``<job>@<location id>`` for a preset other than the install default. ``location_id`` is
    recorded alongside it so consumers can group per-location executions back under their
    base job.
    """
    with _cache_file_write_lock():
        shared = _read_shared_cache()
        if "_cache_metrics" not in shared:
            shared["_cache_metrics"] = {}
        shared["_cache_metrics"][job_name] = {
            "last_run_at": datetime.now(UTC).isoformat(),
            "last_duration_s": round(duration_seconds, 3),
            "last_success": success,
            "location_id": location_id,
        }
        _write_shared_cache(shared)


def get_cache_metrics() -> dict[str, Any]:
    """Return per-job execution metrics from shared cache."""
    with _cache_file_read_lock():
        shared = _read_shared_cache()
    return shared.get("_cache_metrics", {})
