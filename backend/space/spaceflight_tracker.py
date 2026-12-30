"""
Spaceflight data service - Launch Library 2 (The Space Devs)
Fetches upcoming/past launches, current astronauts in space, and space events.

Free tier: ~15 requests/hour without auth key; caching keeps live calls minimal.
API base:  https://ll.thespacedevs.com/2.2.0/
Docs:      https://thespacedevs.com/llapi
"""

import hashlib
import json
import math
import os
import threading
import time
import urllib.parse
import uuid
from collections.abc import Callable
from contextlib import suppress
from datetime import UTC, datetime
from typing import Any

import requests

from utils import outbound
from utils.constants import DATA_DIR_CACHE
from utils.logging_config import get_logger
from utils.lru_cache import LruCache
from utils.web_links import web_link

logger = get_logger(__name__)

_LL2_BASE = "https://ll.thespacedevs.com/2.2.0"
_REQUEST_TIMEOUT = 15
_SPACEFLIGHT_IMAGES_DIR = os.path.join(DATA_DIR_CACHE, 'spaceflight_images')
_SPACEFLIGHT_BACKOFF_FILE = os.path.join(DATA_DIR_CACHE, 'spaceflight_backoff.json')

# Grace window for prune_image_cache: never delete an image written within this many
# seconds. The three spaceflight caches refresh as parallel jobs, so a just-downloaded
# image may not yet be referenced in the shared cache when the events job runs its
# prune - without the grace it would be deleted as an orphan and immediately re-fetched.
_PRUNE_GRACE_SECONDS = 600

# Keys of the normalised data holding an image the pages display
_IMAGE_KEYS = ("image_url", "profile_image")

# What the pages have a use for: a longer text is cut, and so is a longer list
_MAX_TEXT_LENGTH = 5000
_MAX_RECORDS = 100
_MAX_EXPEDITIONS = 5

_STATION_ABBREV_MAP: dict[str, str] = {
    "international space station": "ISS",
    "tiangong space station": "CSS",
    "tiangong": "CSS",
}


# The largest Launch Library pictures are around 10 MB.
_MAX_IMAGE_BYTES = 30 * 1024 * 1024
_IMAGE_TOTAL_SECONDS = 60
# A list of launches with all their details is a few hundred KB
_ANSWER_MAX_BYTES = 5 * 1024 * 1024


def _is_image(content: bytes) -> bool:
    """True when *content* starts like a picture browsers display (JPEG, PNG, GIF, WebP, AVIF)."""
    if content.startswith((b'\xff\xd8\xff', b'\x89PNG\r\n\x1a\n', b'GIF87a', b'GIF89a')):
        return True
    return (content[:4], content[8:12]) == (b'RIFF', b'WEBP') or content[4:12] in (b'ftypavif', b'ftypavis')


def download_image(url: str, local_path: str) -> None:
    """Store the picture found at *url*, an address given by Launch Library, as *local_path*.

    Raises when the address is not a public https one, or when the answer is not a picture of a
    sensible size; nothing is written then.
    """
    response = outbound.get_public(
        url, timeout=_REQUEST_TIMEOUT, seconds=_IMAGE_TOTAL_SECONDS, max_bytes=_MAX_IMAGE_BYTES
    )
    response.raise_for_status()
    content = response.content
    if not _is_image(content):
        raise ValueError('the answer is not an image')

    os.makedirs(os.path.dirname(local_path), exist_ok=True)
    tmp_path = f'{local_path}.tmp-{os.getpid()}-{uuid.uuid4().hex[:8]}'
    try:
        with open(tmp_path, 'wb') as fh:
            fh.write(content)
        os.replace(tmp_path, local_path)
    except OSError:
        with suppress(OSError):
            os.remove(tmp_path)
        # Windows refuses to replace a file that another download is writing: it is stored all the same
        if not os.path.exists(local_path):
            raise


def _cache_image(url: str | None) -> str | None:
    """
    Download *url* into the local image cache directory and return the local
    serving path ``/api/spaceflight/img/<hash>.<ext>``.
    Also writes a ``<filename>.url`` sidecar so the serve endpoint can
    re-download the image if the file is later deleted.
    Returns None when the image cannot be stored: the card is then shown without it, and the
    next refresh tries again. The browser is never sent to the original address.
    """
    if not url:
        return url
    try:
        url_hash = hashlib.md5(url.encode()).hexdigest()
        ext = os.path.splitext(url.split('?')[0])[1].lower()
        if ext not in ('.jpg', '.jpeg', '.png', '.webp', '.gif'):
            ext = '.jpg'
        filename = f"{url_hash}{ext}"
        local_path = os.path.join(_SPACEFLIGHT_IMAGES_DIR, filename)
        if not os.path.exists(local_path):
            download_image(url, local_path)
        # Always (re)write the sidecar so we can recover later
        with open(local_path + '.url', 'w', encoding='utf-8') as sf:
            sf.write(url)
        return f"/api/spaceflight/img/{filename}"
    except Exception as exc:
        logger.debug("Failed to cache spaceflight image %s: %s", url, exc)
        return None


# Backoff after a failure: no call to the same path for a while. After a rate-limit error (429)
# no call at all, under the _WHOLE_API key, for up to _BACKOFF_TTL seconds: the quota is one for
# the whole API, and a call made while it recovers only counts against it.
_BACKOFF_TTL = 3600  # seconds - match the spaceflight launches TTL
_WHOLE_API = "*"
_backoff_until: dict[str, float] = {}


def _load_backoff_state() -> dict[str, float]:
    """Load persisted per-path LL2 backoff expirations from disk."""
    try:
        if not os.path.exists(_SPACEFLIGHT_BACKOFF_FILE):
            return {}
        with open(_SPACEFLIGHT_BACKOFF_FILE, encoding='utf-8') as fh:
            raw = json.load(fh)
        now_ts = time.time()
        state = {}
        for path, exp in (raw or {}).items():
            try:
                exp_val = float(exp)
            except TypeError, ValueError:
                continue
            if exp_val > now_ts:
                state[str(path)] = exp_val
        return state
    except Exception as exc:
        logger.debug("Failed to read LL2 backoff state: %s", exc)
        return {}


def _save_backoff_state() -> None:
    """Persist active LL2 backoff expirations to disk for cross-worker reuse."""
    try:
        os.makedirs(DATA_DIR_CACHE, exist_ok=True)
        now_ts = time.time()
        active = {k: v for k, v in dict(_backoff_until).items() if v > now_ts}  # copy: request threads write it
        with open(_SPACEFLIGHT_BACKOFF_FILE, 'w', encoding='utf-8') as fh:
            json.dump(active, fh)
    except Exception as exc:
        logger.debug("Failed to persist LL2 backoff state: %s", exc)


_backoff_until = _load_backoff_state()


def _get(path: str, params: dict[str, Any] | None = None) -> dict[str, Any] | None:
    """Execute a GET request against the LL2 API and return the JSON response."""
    # Re-load shared backoff state so restarts/other workers don't re-hit rate limits.
    _backoff_until.update(_load_backoff_state())

    # Respect the backoff: return None early without making a network call
    for key in (_WHOLE_API, path):
        remaining = _backoff_until.get(key, 0) - time.time()
        if remaining > 0:
            logger.debug("LL2 API backoff active for %s - skipping (%.0fs remaining)", key, remaining)
            return None
        if _backoff_until.pop(key, None):
            _save_backoff_state()

    url = f"{_LL2_BASE}{path}"
    try:
        resp = outbound.get(url, params=params, timeout=_REQUEST_TIMEOUT, max_bytes=_ANSWER_MAX_BYTES)
        resp.raise_for_status()
        data = resp.json()
        if not isinstance(data, dict):
            raise ValueError("the answer is not a JSON object")
        _backoff_until.pop(path, None)  # clear any stale backoff on success
        _save_backoff_state()
        return data
    except requests.exceptions.Timeout:
        _backoff_until[path] = time.time() + 900  # 15 min backoff on timeout
        _save_backoff_state()
        logger.warning("LL2 API timeout for %s", url)
    except requests.exceptions.HTTPError as exc:
        response = exc.response
        sc = response.status_code if response is not None else 0
        if sc == 429:
            try:
                retry_after = int((response.headers if response is not None else {}).get("Retry-After", _BACKOFF_TTL))
            except TypeError, ValueError:
                retry_after = _BACKOFF_TTL  # the header may also hold a date
            backoff = min(max(retry_after, 60), _BACKOFF_TTL)
            _backoff_until[_WHOLE_API] = time.time() + backoff
            _save_backoff_state()
            logger.warning("LL2 API 429 for %s - no call to the API for %ds", url, backoff)
        else:
            _backoff_until[path] = time.time() + 900  # 15 min backoff on HTTP errors
            _save_backoff_state()
            logger.warning("LL2 API HTTP error %s for %s", sc, url)
    except Exception as exc:
        _backoff_until[path] = time.time() + 900  # 15 min backoff on other failures
        _save_backoff_state()
        logger.warning("LL2 API request failed for %s: %s", url, exc)
    return None


# ---------------------------------------------------------------------------
# Data normalizers - map raw LL2 objects to slim, serialisable dicts
# ---------------------------------------------------------------------------


def _plain(record: dict[str, Any]) -> dict[str, Any]:
    """*record* with plain values only: texts of a sensible length, numbers, booleans or None."""
    return {key: _plain_value(value) for key, value in record.items()}


def _plain_value(value: Any) -> str | int | float | bool | None:
    if isinstance(value, str):
        return value[:_MAX_TEXT_LENGTH]
    # JSON as browsers read it has no NaN nor infinity
    return value if isinstance(value, (bool, int, float)) and math.isfinite(value) else None


def _normalise_all(raw: Any, normalise: Callable[[dict[str, Any]], dict[str, Any]]) -> list[dict[str, Any]]:
    """Each record of a list given by the API, without those that do not have the expected form."""
    records = []
    for item in (raw if isinstance(raw, list) else [])[:_MAX_RECORDS]:
        try:
            records.append(normalise(item))
        except Exception as exc:
            logger.warning("A record of the LL2 API was left out: %s", type(exc).__name__)
    return records


def _normalise_launch(raw: dict[str, Any]) -> dict[str, Any]:
    """Slim representation of a launch object."""
    status = raw.get("status") or {}
    rocket = raw.get("rocket") or {}
    config = rocket.get("configuration") or {}
    mission = raw.get("mission") or {}
    pad = raw.get("pad") or {}
    pad_location = pad.get("location") or {}
    agency = raw.get("launch_service_provider") or {}

    record = {
        "id": raw.get("id"),
        "name": raw.get("name"),
        "slug": raw.get("slug"),
        "net": raw.get("net"),  # ISO 8601 NET launch date
        "window_start": raw.get("window_start"),
        "window_end": raw.get("window_end"),
        "status_id": status.get("id"),
        "status_abbrev": status.get("abbrev"),  # Go / Hold / TBC / etc.
        "status_name": status.get("name"),
        "status_description": status.get("description"),
        "rocket_name": config.get("full_name") or config.get("name"),
        "rocket_family": config.get("family"),
        "mission_name": mission.get("name"),
        "mission_type": mission.get("type"),
        "mission_description": mission.get("description"),
        "orbit": (mission.get("orbit") or {}).get("abbrev"),
        "pad_name": pad.get("name"),
        "pad_location_name": pad_location.get("name"),
        "pad_location_country": pad_location.get("country_code"),
        "agency_name": agency.get("name"),
        "agency_abbrev": agency.get("abbrev"),
        "agency_type": agency.get("type"),
        "image_url": _cache_image(
            raw.get("image") if isinstance(raw.get("image"), str) else (raw.get("image") or {}).get("image_url")
        ),
        "webcast_live": raw.get("webcast_live", False),
        "video_url": web_link(raw.get("vidURL"))
        or next((link for v in (raw.get("vidURLs") or []) if (link := web_link(v.get("url")))), None),
        "info_url": web_link(raw.get("infoURL")),
    }
    return _plain(record)


def _normalise_astronaut(raw: dict[str, Any]) -> dict[str, Any]:
    """Slim representation of an astronaut."""
    agency = raw.get("agency") or {}
    record = {
        "id": raw.get("id"),
        "name": raw.get("name"),
        "nationality": raw.get("nationality"),
        "agency_name": agency.get("name"),
        "agency_abbrev": agency.get("abbrev"),
        "profile_image": _cache_image(raw.get("profile_image")),
        "status": (raw.get("status") or {}).get("name"),
        "currently_in_space": raw.get("in_space"),
        "time_in_space": raw.get("time_in_space"),
        "bio": raw.get("bio"),
        "wiki_url": web_link(raw.get("wiki")),
    }
    return _plain(record)


def _normalise_crew_member(raw: dict[str, Any]) -> dict[str, Any]:
    """Slim representation of a crew member of an expedition."""
    ast = raw.get("astronaut") or {}
    agency = ast.get("agency") or {}
    return _plain(
        {
            "name": ast.get("name"),
            "nationality": ast.get("nationality"),
            "agency_name": agency.get("name"),
            "agency_abbrev": agency.get("abbrev"),
            "role": (raw.get("role") or {}).get("role"),
            "profile_image": _cache_image(ast.get("profile_image")),
        }
    )


def _normalise_expedition(raw: dict[str, Any]) -> dict[str, Any]:
    """Slim representation of a space station expedition."""
    station = raw.get("spacestation") or {}
    station_name = station.get("name")
    crew = _normalise_all(raw.get("crew"), _normalise_crew_member)
    record = {
        "id": raw.get("id"),
        "name": raw.get("name"),
        "start": raw.get("start"),
        "end": raw.get("end"),
        "station_name": station_name,
        "station_abbrev": _STATION_ABBREV_MAP.get(station_name.casefold()) if station_name else None,
        "crew_count": len(crew),
        "mission_patch": raw.get("mission_patch"),
        "wiki_url": web_link(raw.get("wiki")),
    }
    return {**_plain(record), "crew": crew}


def _normalise_event(raw: dict[str, Any]) -> dict[str, Any]:
    """Slim representation of a space event."""
    event_type = raw.get("type") or {}
    programs = _normalise_all(raw.get("programs"), lambda program: _plain({"name": program.get("name")}))
    record = {
        "id": raw.get("id"),
        "name": raw.get("name"),
        "slug": raw.get("slug"),
        "type_name": event_type.get("name"),
        "description": raw.get("description"),
        "date": raw.get("date"),
        "location": raw.get("location"),
        "video_url": web_link(raw.get("video_url")),
        "webcast_live": raw.get("webcast_live", False),
        "news_url": web_link(raw.get("news_url")),
        "image_url": _cache_image(
            raw.get("feature_image")
            if isinstance(raw.get("feature_image"), str)
            else (raw.get("feature_image") or {}).get("image_url")
        ),
    }
    return {**_plain(record), "programs": [program["name"] for program in programs if program["name"]]}


# ---------------------------------------------------------------------------
# Public fetch functions
# ---------------------------------------------------------------------------


def _listing(
    raw: dict[str, Any] | None, normalise: Callable[[dict[str, Any]], dict[str, Any]]
) -> dict[str, Any] | None:
    """What the pages show of a list answer; None without an answer, or when no record of it is usable."""
    if raw is None:
        return None
    results = _normalise_all(raw.get("results"), normalise)
    if raw.get("results") and not results:
        return None
    return {
        "count": _plain_value(raw.get("count", len(results))),
        "results": results,
        "fetched_at": datetime.now(UTC).isoformat(),
    }


def get_upcoming_launches(limit: int = 12) -> dict[str, Any] | None:
    """Fetch upcoming launches (NET ≥ now)."""
    return _listing(_get("/launch/upcoming/", params={"limit": limit, "format": "json"}), _normalise_launch)


def get_past_launches(limit: int = 10) -> dict[str, Any] | None:
    """Fetch recent past launches (NET < now), sorted descending."""
    params = {"limit": limit, "format": "json", "ordering": "-net"}
    return _listing(_get("/launch/previous/", params=params), _normalise_launch)


def get_iss_crew() -> dict[str, Any] | None:
    """Fetch all currently active space station expeditions (ISS, CSS, etc.)."""
    raw = _get("/expedition/", params={"format": "json", "limit": _MAX_EXPEDITIONS, "ordering": "-start"})
    if raw is None:
        return None
    expeditions = raw.get("results")
    active = []
    for exp in (expeditions if isinstance(expeditions, list) else [])[:_MAX_EXPEDITIONS]:
        if not isinstance(exp, dict) or exp.get("end"):
            continue
        # The list endpoint omits crew - fetch the detail endpoint to get it
        if not exp.get("crew") and isinstance(exp.get("id"), int):
            detail = _get(f"/expedition/{exp['id']}/", params={"format": "json"})
            if detail:
                exp = detail
        active += _normalise_all([exp], _normalise_expedition)
    return {
        "expeditions": active,
        "fetched_at": datetime.now(UTC).isoformat(),
    }


def get_astronauts_in_space() -> dict[str, Any] | None:
    """Fetch all astronauts currently in space."""
    params = {"in_space": "true", "limit": 30, "format": "json"}
    return _listing(_get("/astronaut/", params=params), _normalise_astronaut)


def get_upcoming_space_events(limit: int = 15) -> dict[str, Any] | None:
    """Fetch upcoming space events (dockings, EVAs, milestones…)."""
    return _listing(_get("/event/upcoming/", params={"limit": limit, "format": "json"}), _normalise_event)


# ---------------------------------------------------------------------------
# Live vidURLs - lazy detail-endpoint fetch (free tier: ~15 req/hour)
# Per-launch in-process cache.
# ---------------------------------------------------------------------------
_VIDURLS_TTL = 900  # seconds
_vidurls_cache = LruCache(50)
# One request at a time: the others then find its answer
_VIDURLS_LOCK = threading.Lock()


def is_live_launch(launches: Any, launch_id: str) -> bool:
    """True when *launch_id* is one of *launches* (the cached launches) and is being broadcast."""
    if not isinstance(launches, dict):
        return False
    return any(
        launch.get("id") == launch_id and launch.get("webcast_live") is True
        for part in ("upcoming", "past")
        for launch in ((launches.get(part) or {}).get("results") or [])
    )


def get_launch_vidurls(launch_id: str) -> list[dict[str, Any]]:
    """
    Fetch the vidURLs for a single launch from the LL2 detail endpoint.
    Results are cached in-process for _VIDURLS_TTL seconds to protect the
    free-tier rate limit (this endpoint is only called for live launches when
    a user opens the modal).

    Returns a list sorted best-first: YouTube preferred, then by descending priority.
    """
    if not _VIDURLS_LOCK.acquire(timeout=_REQUEST_TIMEOUT):
        return []
    try:
        entry = _vidurls_cache.get(launch_id)
        if entry and (time.time() - entry["ts"]) < _VIDURLS_TTL:
            return entry["data"]
        raw = _get(f"/launch/{launch_id}/", params={"format": "json"})
        if raw is None:
            return []
        result = _sorted_videos(raw.get("vidURLs"))
        _vidurls_cache.put(launch_id, {"data": result, "ts": time.time()})
        return result
    finally:
        _VIDURLS_LOCK.release()


def _normalise_video(raw: dict[str, Any]) -> dict[str, Any]:
    """Slim representation of a video of a launch."""
    priority = raw.get("priority")
    record = {
        "url": web_link(raw.get("url")),
        "title": raw.get("title"),
        "source": raw.get("source"),
        "publisher": raw.get("publisher"),
        "type": (raw.get("type") or {}).get("name"),
        "priority": priority if isinstance(priority, int) else 0,
    }
    return _plain(record)


def _sorted_videos(vid_urls: Any) -> list[dict[str, Any]]:
    """The videos that have a usable link, best first."""
    result = [video for video in _normalise_all(vid_urls, _normalise_video) if video["url"]]

    # Sort: YouTube first (embeddable), then by descending priority
    def _is_youtube(url: str) -> bool:
        try:
            host = urllib.parse.urlparse(url).hostname or ""
            return host == "www.youtube.com" or host == "youtube.com"
        except Exception:
            return False

    def _sort_key(v: dict[str, Any]) -> tuple[Any, ...]:
        is_yt = 1 if _is_youtube(v.get("url") or "") else 0
        return (-is_yt, -(v.get("priority") or 0))

    result.sort(key=_sort_key)
    return result


# ---------------------------------------------------------------------------
# Image cache pruning - remove files no longer referenced by active cache data
# ---------------------------------------------------------------------------


def prune_image_cache(active_data: list[Any]) -> None:
    """
    Delete images from the local spaceflight_images directory that are no longer
    referenced in *active_data* (a flat list of all image path strings currently
    in use, e.g. '/api/spaceflight/img/<hash>.jpg').

    Call this after every full spaceflight cache refresh so orphaned images from
    old launches / retired astronauts don't accumulate indefinitely.
    """
    if not os.path.isdir(_SPACEFLIGHT_IMAGES_DIR):
        return

    # Build the set of filenames that are still in use
    in_use: set[Any] = set()
    for path in active_data:
        if path and isinstance(path, str) and path.startswith("/api/spaceflight/img/"):
            in_use.add(os.path.basename(path))

    now_ts = time.time()
    removed = 0
    freed = 0
    for fname in os.listdir(_SPACEFLIGHT_IMAGES_DIR):
        # Keep in-use images and the ".url" recovery sidecar of any in-use image.
        base_name = fname[:-4] if fname.endswith('.url') else fname
        if base_name in in_use:
            continue
        fpath = os.path.join(_SPACEFLIGHT_IMAGES_DIR, fname)
        try:
            # Grace period: never delete a file a concurrent refresh just wrote.
            if now_ts - os.path.getmtime(fpath) < _PRUNE_GRACE_SECONDS:
                continue
            size = os.path.getsize(fpath)
            os.remove(fpath)
            removed += 1
            freed += size
        except OSError as exc:
            logger.warning("Could not remove stale spaceflight image %s: %s", fpath, exc)

    if removed:
        logger.info(
            "Pruned %d stale spaceflight image(s), freed %.1f KB",
            removed,
            freed / 1024,
        )


def spaceflight_cache_images_intact(cache_data: dict[str, Any]) -> bool:
    """
    Return True if every image of *cache_data* is stored on this server: a
    ``/api/spaceflight/img/`` path with a corresponding file on disk.

    Returns True when *cache_data* is None/empty (no images to check).
    Returns False as soon as the first missing image is detected, or an image left
    at its original address by an older version, so the caller can immediately
    invalidate the cache and schedule a re-fetch.
    """
    if not cache_data:
        return True

    def _walk(obj: int | list[dict[str, Any]] | str | tuple[Any, ...] | dict[str, Any]):
        if isinstance(obj, str):
            if obj.startswith("/api/spaceflight/img/"):
                fname = os.path.basename(obj)
                fpath = os.path.join(_SPACEFLIGHT_IMAGES_DIR, fname)
                if not os.path.exists(fpath):
                    logger.debug("Spaceflight image missing from disk: %s", fpath)
                    return False
        elif isinstance(obj, dict):
            for key, v in obj.items():
                if key in _IMAGE_KEYS and isinstance(v, str) and v.startswith(("http://", "https://")):
                    return False
                if not _walk(v):
                    return False
        elif isinstance(obj, (list, tuple)):
            for item in obj:
                if not _walk(item):
                    return False
        return True

    return _walk(cache_data)
