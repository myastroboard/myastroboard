"""
Deep Sky Object metadata and image integration.

Provides:
  Phase 1 - Object resolution via SIMBAD TAP (identifier → name, type, RA/DEC, aliases)
  Phase 2 - DSS2 colour image: CDS hips2fits, or a cut-out rendered from a HiPS mirror
  Phase 3 - Localized description via Wikipedia REST API with language fallback chain
"""

import json
import os
import re
import sys
import time
import urllib.parse
import uuid
from contextlib import contextmanager, suppress
from typing import Any

import requests

from utils import fix_astropy_constellation_name, outbound
from utils.constants import DATA_DIR_CACHE
from utils.file_cache import WritePruner, prune_oldest_files
from utils.logging_config import get_logger

# Windows-compatible file locking (mirrors cache_store.py's cross-platform pattern).
if sys.platform == 'win32':
    import msvcrt
else:  # pragma: no cover - import-time platform choice; the flock calls are tested
    import fcntl

logger = get_logger(__name__)

# ──────────────────────────────────────────────
# Constants
# ──────────────────────────────────────────────

REQUEST_TIMEOUT = 10  # seconds

# Connect timeout for the CDS services and their mirrors. A healthy server accepts a
# connection in well under a second; an unreachable one (CDS during its November 2026
# incident) would otherwise hold the request for the whole REQUEST_TIMEOUT before the
# next mirror is tried. The read timeout stays generous: hips2fits renders slowly.
CONNECT_TIMEOUT = 3  # seconds
UPSTREAM_TIMEOUT: tuple[float, float] = (CONNECT_TIMEOUT, REQUEST_TIMEOUT)

# Whitelist of Wikipedia language codes that the endpoint accepts.
_ALLOWED_LANGS: frozenset[Any] = frozenset(
    [
        'en',
        'fr',
        'de',
        'es',
        'it',
        'pt',
        'ca',
        'nl',
        'ru',
        'ja',
        'zh',
        'pl',
        'sv',
        'uk',
        'ar',
        'cs',
        'ko',
        'hu',
        'fi',
        'no',
        'da',
    ]
)

# Allowed characters in an astronomical object identifier.
# Permits: letters, digits, space, +, -, ., *, /, '  (e.g. "NGC 2632", "alpha Cen")
_IDENT_RE = re.compile(r"^[A-Za-z0-9 +\-_.*/']+$")

# Pre-built Wikipedia base URLs keyed by lang code - the hostname is never
# constructed from user input, which prevents SSRF (CodeQL CWE-918).
_WIKIPEDIA_BASES: dict[str, str] = {
    lang: f'https://{lang}.wikipedia.org/api/rest_v1/page/summary/'
    for lang in [
        'en',
        'fr',
        'de',
        'es',
        'it',
        'pt',
        'ca',
        'nl',
        'ru',
        'ja',
        'zh',
        'pl',
        'sv',
        'uk',
        'ar',
        'cs',
        'ko',
        'hu',
        'fi',
        'no',
        'da',
    ]
}
# SIMBAD TAP endpoints, tried in this order: CDS itself, then the mirrors CDS lists at
# https://cds.unistra.fr/ (IDIA South Africa, CfA Harvard). IDIA comes first: in December
# 2026 the CfA one left many requests without an answer, a full read timeout each time. Each
# id is also its backoff key; the CDS one keeps the historical 'simbad' key.
SIMBAD_TAP_ENDPOINTS: tuple[tuple[str, str], ...] = (
    ('simbad', 'https://simbad.cds.unistra.fr/simbad/sim-tap/sync'),
    ('simbad:idia', 'https://simbad.idia.ac.za/simbad/sim-tap/sync'),
    ('simbad:cfa', 'https://simbad.cfa.harvard.edu/simbad/sim-tap/sync'),
)
HIPS2FITS_URL = 'https://alasky.cds.unistra.fr/hips-image-services/hips2fits'

# Mirrors of the DSS2 colour HiPS (CDS/P/DSS2/color), tried in this order when hips2fits
# fails. They publish the CDS tiles unchanged; hips_cutout renders the cut-out from them.
# List published by CDS during its November 2026 incident: https://aladin.cds.unistra.fr/
DSS2_HIPS_MIRRORS: tuple[tuple[str, str], ...] = (
    ('esa', 'https://skies.esac.esa.int/DSSColor'),
    ('mast', 'https://stpubdata.s3.us-east-1.amazonaws.com/mast/skybackgrounds/DSSColor'),
    ('csiro', 'https://casda.csiro.au/hips/DSS2/color'),
    ('china-vo', 'https://hips.china-vo.org/m/CDS_P_DSS2_color'),
)

# Attribution of every DSS2 image, whichever server delivered it: the survey is the
# STScI/NASA Digitized Sky Survey, coloured and cut into HiPS tiles by CDS.
DSS2_IMAGE_CREDIT = 'DSS2 Color / CDS HiPS'

# (connect, read) seconds for one mirror tile.
_HIPS_TILE_TIMEOUT = (CONNECT_TIMEOUT, 15)
# An image drawn by hips2fits, 1000 pixels wide at most: a few hundred KB, sometimes slow to come
_IMAGE_TOTAL_SECONDS = 60
_IMAGE_MAX_BYTES = 10 * 1024 * 1024
_JPEG_SIGNATURE = b'\xff\xd8\xff'

# Local on-disk cache for hips2fits imagery, keyed by (ra, dec) - DSS2 survey
# tiles never change, so an image is kept until the cache outgrows its cap; the
# oldest are then deleted, and fetched again on demand by the image route.
OBJECT_IMAGE_CACHE_DIR = os.path.join(DATA_DIR_CACHE, 'object_images')
# About 7000 of the 400 px thumbnails: the catalogues hold close to 18000 objects.
OBJECT_IMAGE_CACHE_MAX_BYTES = 200 * 1024 * 1024
_PRUNE_EVERY_WRITES = 20


# ──────────────────────────────────────────────
# Upstream backoff
# ──────────────────────────────────────────────
#
# A single object-info request can call SIMBAD (2x on fallback), Wikipedia
# and hips2fits. Pages like the beginner-catalogue grid render many objects
# at once, each firing its own request - so when an upstream is unreachable,
# every card independently eats a full REQUEST_TIMEOUT (or two, for SIMBAD's
# identifier-variant retry) instead of failing fast. Once one call to a given
# service fails, back off from that service for a while so the rest of the
# burst (and any page reloads within the window) return immediately instead
# of stacking up multi-second timeouts.

_BACKOFF_FILE = os.path.join(DATA_DIR_CACHE, 'object_info_backoff.json')
_BACKOFF_LOCK_FILE = os.path.join(DATA_DIR_CACHE, 'object_info_backoff.lock')
_BACKOFF_TTL = 300  # seconds
_backoff_until: dict[str, float] = {}
_backoff_state: dict[str, float | None] = {'mtime_seen': None}


@contextmanager
def _backoff_file_lock():
    """Cross-platform exclusive lock guarding writes to _BACKOFF_FILE across workers."""
    os.makedirs(DATA_DIR_CACHE, exist_ok=True)
    lock_file = open(_BACKOFF_LOCK_FILE, 'a+')
    try:
        if sys.platform == 'win32':
            msvcrt.locking(lock_file.fileno(), msvcrt.LK_LOCK, 1)
        else:
            fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX)
        yield
    finally:
        try:
            if sys.platform == 'win32':
                msvcrt.locking(lock_file.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)
        finally:
            lock_file.close()


def _load_backoff_state() -> dict[str, float]:
    """Load persisted per-service backoff expirations from disk."""
    try:
        if not os.path.exists(_BACKOFF_FILE):
            return {}
        with open(_BACKOFF_FILE, encoding='utf-8') as fh:
            raw = json.load(fh)
        now_ts = time.time()
        return {str(k): float(v) for k, v in (raw or {}).items() if float(v) > now_ts}
    except Exception as exc:
        logger.debug(f'Failed to read object_info backoff state: {exc}')
        return {}


def _save_backoff_state() -> None:
    """Persist active backoff expirations to disk so all workers see them.

    Writes under an exclusive cross-worker lock to a temp file followed by an
    atomic rename, so a concurrent writer can never leave readers looking at a
    torn/corrupted JSON file.
    """
    try:
        os.makedirs(DATA_DIR_CACHE, exist_ok=True)
        now_ts = time.time()
        # dict() copies in one step; iterating the live dict races with other request threads.
        active = {k: v for k, v in dict(_backoff_until).items() if v > now_ts}
        tmp_path = f'{_BACKOFF_FILE}.tmp-{os.getpid()}'
        with _backoff_file_lock():
            with open(tmp_path, 'w', encoding='utf-8') as fh:
                json.dump(active, fh)
            os.replace(tmp_path, _BACKOFF_FILE)
    except Exception as exc:
        logger.debug(f'Failed to persist object_info backoff state: {exc}')


def _refresh_backoff_state_if_changed() -> None:
    """Re-read the shared backoff file only when another worker has actually changed it."""
    try:
        mtime = os.path.getmtime(_BACKOFF_FILE)
    except OSError:
        mtime = None
    if mtime != _backoff_state['mtime_seen']:
        _backoff_state['mtime_seen'] = mtime
        _backoff_until.update(_load_backoff_state())


_backoff_until.update(_load_backoff_state())
try:
    _backoff_state['mtime_seen'] = os.path.getmtime(_BACKOFF_FILE)
except OSError:  # pragma: no cover - module-import-time bootstrap; exercised per-call by
    _backoff_state['mtime_seen'] = None  # the identical try/except in _refresh_backoff_state_if_changed()


def _is_backed_off(service: str) -> bool:
    """True if *service* recently failed and should be skipped without a network call."""
    _refresh_backoff_state_if_changed()
    exp = _backoff_until.get(service)
    if exp and exp > time.time():
        return True
    if exp:
        _backoff_until.pop(service, None)
        _save_backoff_state()
    return False


def _trigger_backoff(service: str) -> None:
    _backoff_until[service] = time.time() + _BACKOFF_TTL
    _save_backoff_state()


# Statuses that answer one request ("this query is wrong"), not the state of the service. 404 is not
# one of them: the addresses are fixed, so it means that the service is gone from there (every SIMBAD
# address of CDS during its incident). Where it does answer one request - a Wikipedia page, a sky
# tile - it is handled before it becomes an error.
_REQUEST_REFUSED_STATUSES = frozenset({400, 406, 413, 414, 422})


def _is_outage(error: Exception) -> bool:
    """Whether a failed request says that the service is down, busy or closed to us.

    A backoff stops the lookups of every user, so a name the service cannot answer for must not
    start one.
    """
    response = getattr(error, 'response', None)
    return getattr(response, 'status_code', None) not in _REQUEST_REFUSED_STATUSES


def _clear_backoff(service: str) -> None:
    if _backoff_until.pop(service, None) is not None:
        _save_backoff_state()


# ──────────────────────────────────────────────
# Input validation
# ──────────────────────────────────────────────


def is_safe_identifier(identifier: str) -> bool:
    """Return True only if *identifier* contains safe characters for an object name."""
    return bool(identifier) and len(identifier) <= 64 and '..' not in identifier and bool(_IDENT_RE.match(identifier))


def _sanitize_lang(lang: str) -> str:
    """Return *lang* if it is in the allowed set, otherwise 'en'."""
    return lang if lang in _ALLOWED_LANGS else 'en'


# ──────────────────────────────────────────────
# Phase 1 - Object resolution (SIMBAD TAP)
# ──────────────────────────────────────────────


def _simbad_query(adql: str) -> dict[str, Any] | None:
    """Execute an ADQL query against SIMBAD TAP and return the JSON payload.

    The endpoints of ``SIMBAD_TAP_ENDPOINTS`` are tried in turn, each with its own
    backoff, so CDS being down costs one connect timeout and then goes straight to a
    mirror. Returns None when no endpoint answers.
    """
    for service, url in SIMBAD_TAP_ENDPOINTS:
        if _is_backed_off(service):
            continue
        try:
            resp = outbound.get(
                url,
                params={
                    'REQUEST': 'doQuery',
                    'LANG': 'ADQL',
                    'FORMAT': 'json',
                    'QUERY': adql,
                },
                timeout=UPSTREAM_TIMEOUT,
                headers={'Accept': 'application/json'},
            )
            resp.raise_for_status()
            payload = resp.json()
        except (requests.RequestException, ValueError) as exc:
            logger.warning(f'SIMBAD TAP request to {service} failed: {exc}')
            if _is_outage(exc):
                _trigger_backoff(service)
            continue
        _clear_backoff(service)
        return payload
    return None


def _sort_aliases(aliases: list[str]) -> list[str]:
    """
    Return *aliases* sorted so that well-known catalogue names come first
    and noisy survey identifiers (NVSS, TGSS, Gaia, 2MASS, SDSS, …) come last.

    Priority tiers (lower = shown earlier):
     -1 - SIMBAD proper/common name ("NAME Vega", "NAME Polaris", …)
      0 - Messier (M \\d)
      1 - NGC / IC
      2 - Caldwell (C \\d), named common names without survey keywords
      3 - Other recognisable catalogue prefixes (UGC, MCG, PGC, LMC, SMC, …)
          and Bayer-style star designations ("* alf Lyr")
      4 - Everything else (incl. Flamsteed star designations "* 3 Lyr" and
          HD/HIP/SAO/TYC catalogue numbers)
      5 - Known noisy survey prefixes (NVSS, TGSS, Gaia, 2MASS, SDSS, WISE, …)
    """
    _SURVEY_PREFIXES = (
        '2MASS',
        '2MASX',
        'NVSS',
        'TGSS',
        'TGSSADR',
        'GAIA',
        'SDSS',
        'WISE',
        'IRAS',
        'ROSAT',
        'XMM',
        'CHANDRA',
        'FIRST',
        'WENSS',
        'SUMSS',
        'GLEAM',
        'LOTSS',
        'RACS',
        'VLASS',
    )
    _KNOWN_PREFIXES = (
        ('M ', 0),
        ('NGC ', 1),
        ('IC ', 1),
        ('C ', 2),
        ('UGC ', 3),
        ('MCG ', 3),
        ('PGC ', 3),
        ('LMC', 3),
        ('SMC', 3),
    )

    def _priority(alias: str) -> tuple[Any, ...]:
        up = alias.upper()
        if up.startswith('NAME '):
            return (-1, alias.lower())
        for prefix, tier in _KNOWN_PREFIXES:
            if up.startswith(prefix.upper()):
                return (tier, alias.lower())
        if alias.startswith('* '):
            # Star designation: "* alf Lyr" (Bayer) vs "* 3 Lyr" (Flamsteed).
            # Bayer letters are recognisable ("Alpha Lyrae"); bare Flamsteed
            # numbers are obscure, so only the lettered form is promoted.
            first_token = alias[2:].strip().split(' ', 1)[0]
            if first_token and first_token[0].isalpha():
                return (3, alias.lower())
        for survey in _SURVEY_PREFIXES:
            if up.startswith(survey):
                return (5, alias.lower())
        return (4, alias.lower())

    return sorted(aliases, key=_priority)


def _resolve_via_simbad(identifier: str) -> dict[str, Any] | None:
    """
    Resolve *identifier* through SIMBAD TAP.

    Returns a dict:
    {
        'id': str,           # SIMBAD main identifier
        'name': str,         # same as id
        'type': str,         # human-readable object type
        'ra': float | None,  # degrees J2000
        'dec': float | None, # degrees J2000
        'aliases': list[str] # up to 20 alternative identifiers
    }
    or None if the object is not found.
    """
    # Escape single quotes for ADQL injection safety
    safe_id = identifier.replace("'", "''")

    main_query = (
        "SELECT b.main_id, b.otype_txt, b.ra, b.dec "
        "FROM basic AS b "
        "JOIN ident AS i ON b.oid = i.oidref "
        f"WHERE i.id = '{safe_id}'"
    )
    result = _simbad_query(main_query)
    if not result or not result.get('data'):
        return None

    row = result['data'][0]
    cols = [c['name'] for c in result.get('metadata', [])]
    row_dict = dict(zip(cols, row, strict=False))

    main_id = str(row_dict.get('main_id') or '').strip()
    obj_type = str(row_dict.get('otype_txt') or '').strip()
    ra_raw = row_dict.get('ra')
    dec_raw = row_dict.get('dec')

    # Fetch all alternative identifiers
    safe_main = main_id.replace("'", "''")
    alias_query = f"SELECT i.id FROM ident AS i JOIN ident AS ref ON i.oidref = ref.oidref WHERE ref.id = '{safe_main}'"
    alias_result = _simbad_query(alias_query)
    raw_aliases: list[str] = []
    if alias_result and alias_result.get('data'):
        for alias_row in alias_result['data']:
            alias_val = str(alias_row[0]).strip()
            # Exclude only the identifier the user searched for - it is already
            # the modal title, so showing it again as an alias is redundant.
            # Keep main_id even if it differs from identifier: it is a valid
            # "also known as" name (e.g. user clicked "M 100", main_id is "NGC 4258").
            if alias_val and alias_val != identifier:
                raw_aliases.append(alias_val)

    return {
        'id': main_id,
        'name': main_id,
        'type': obj_type,
        'ra': float(ra_raw) if ra_raw is not None else None,
        'dec': float(dec_raw) if dec_raw is not None else None,
        'aliases': _sort_aliases(raw_aliases)[:20],
    }


# Recognized catalog patterns for building catalogue_names dicts from SIMBAD aliases.
# Order matters: higher-priority catalogs are matched first.
_CATALOGUE_ALIAS_PATTERNS: list[tuple[Any, ...]] = [
    (re.compile(r'^M\s+\d+$', re.I), 'Messier'),
    (re.compile(r'^NGC\s+\w+$', re.I), 'OpenNGC'),
    (re.compile(r'^IC\s+\w+$', re.I), 'OpenIC'),
    (re.compile(r'^C\s+\d+$', re.I), 'Caldwell'),
    (re.compile(r'^HIP\s+\d+$', re.I), 'HIP'),
    (re.compile(r'^HD\s+\d+$', re.I), 'HD'),
    (re.compile(r'^SAO\s+\d+$', re.I), 'SAO'),
    (re.compile(r'^TYC\s+\S+$', re.I), 'TYC'),
    (re.compile(r'^UGC\s+\d+$', re.I), 'UGC'),
    (re.compile(r'^PGC\s+\d+$', re.I), 'PGC'),
    (re.compile(r'^MCG\s+\S+$', re.I), 'MCG'),
]


def build_catalogue_names_from_aliases(identifier: str, aliases: list[str]) -> dict[str, str]:
    """Build a {catalogue_key: identifier} dict from a SIMBAD alias list.

    The input identifier is always included under its detected catalog key (or 'Simbad').
    A SIMBAD "NAME <common name>" identifier (e.g. "NAME Vega") is recognised as the
    object's CommonName, stripped of the "NAME " prefix - mirroring the CommonName key
    already used throughout the SkyTonight catalogue system for the same purpose.
    """
    result: dict[str, str] = {}
    for name in [identifier] + aliases:
        stripped = name.strip()
        if 'CommonName' not in result and stripped.upper().startswith('NAME '):
            common = stripped[5:].strip()
            if common:  # pragma: no branch - stripped already has no trailing whitespace, so common can't be empty here
                result['CommonName'] = common
                continue
        for pattern, key in _CATALOGUE_ALIAS_PATTERNS:
            if key not in result and pattern.match(stripped):
                result[key] = stripped
                break
    if not result:
        result['Simbad'] = identifier
    return result


def resolve_identifier_for_catalogue_lookup(identifier: str) -> dict[str, Any] | None:
    """Resolve *identifier* via SIMBAD TAP for the Astrodex catalogue-lookup fallback.

    Returns {'object_type', 'constellation', 'aliases'} or None.
    'constellation' is the full lowercase constellation name derived from RA/Dec via astropy
    (e.g. 'cassiopeia', 'ursa major') - ready for the dropdown without further conversion.
    'aliases' is a sorted list (most recognizable first).
    """
    safe_id = identifier.replace("'", "''")
    main_query = (
        "SELECT b.main_id, b.otype_txt, b.ra, b.dec "
        "FROM basic AS b "
        "JOIN ident AS i ON b.oid = i.oidref "
        f"WHERE i.id = '{safe_id}'"
    )
    result = _simbad_query(main_query)
    if not result or not result.get('data'):
        return None

    row = result['data'][0]
    cols = [c['name'] for c in result.get('metadata', [])]
    row_dict = dict(zip(cols, row, strict=False))

    main_id = str(row_dict.get('main_id') or '').strip()
    obj_type = str(row_dict.get('otype_txt') or '').strip()
    ra_raw = row_dict.get('ra')
    dec_raw = row_dict.get('dec')

    # Derive constellation from coordinates using astropy
    constellation = ''
    if ra_raw is not None and dec_raw is not None:
        try:
            from astropy.coordinates import SkyCoord, get_constellation

            coord = SkyCoord(ra=float(ra_raw), dec=float(dec_raw), unit='deg')
            constellation = fix_astropy_constellation_name(str(get_constellation(coord))).lower()
        except Exception:
            pass  # astropy unavailable or coordinates out of range - constellation stays None

    safe_main = main_id.replace("'", "''")
    alias_query = f"SELECT i.id FROM ident AS i JOIN ident AS ref ON i.oidref = ref.oidref WHERE ref.id = '{safe_main}'"
    alias_result = _simbad_query(alias_query)
    raw_aliases: list[str] = []
    if alias_result and alias_result.get('data'):
        for alias_row in alias_result['data']:
            alias_val = str(alias_row[0]).strip()
            if alias_val:
                raw_aliases.append(alias_val)

    return {
        'object_type': obj_type,
        'constellation': constellation,
        'aliases': _sort_aliases(raw_aliases),
    }


# ──────────────────────────────────────────────
# Phase 2 - Image URL (SkyView / DSS)
# ──────────────────────────────────────────────


def _get_dss_image_url(ra: float, dec: float, size_deg: float = 0.5, size_px: int = 400) -> str:
    """
    Construct a CDS hips2fits URL for a DSS2 color-composite image at the given coordinates.

    The image is a square of ``size_px`` pixels covering ``size_deg`` degrees, north up and
    east left, in gnomonic (TAN) projection. The URL returns a JPEG image directly (no HTML
    wrapper).
    """
    params = {
        'hips': 'CDS/P/DSS2/color',
        'width': str(int(size_px)),
        'height': str(int(size_px)),
        'fov': f'{size_deg:.3f}',
        'projection': 'TAN',
        'coordsys': 'icrs',
        'ra': f'{ra:.6f}',
        'dec': f'{dec:.6f}',
        'format': 'jpg',
    }
    return f"{HIPS2FITS_URL}?{urllib.parse.urlencode(params)}"


# Matches filenames produced by _object_image_filename(), e.g. "10.684000_41.269000.jpg".
# Used to both validate the /api/object-image/<filename> route (path traversal safety)
# and to recover (ra, dec) so a missing/evicted file can be re-fetched on demand.
_OBJECT_IMAGE_FILENAME_RE = re.compile(r'^(-?\d{1,3}\.\d{6})_(-?\d{1,2}\.\d{6})\.jpg$')


def _object_image_filename(ra: float, dec: float) -> str:
    return f'{ra:.6f}_{dec:.6f}.jpg'


def get_object_image_proxy_url(ra: float, dec: float) -> str:
    """Return the local URL that serves a (server-cached) hips2fits image for (ra, dec).

    Used in API responses instead of the raw CDS URL so the browser fetches the
    image from our own server, which fetches it from CDS once and caches it on
    disk afterwards - hips2fits requests are otherwise slow (multi-second).
    """
    return f'/api/object-image/{_object_image_filename(ra, dec)}'


def parse_object_image_filename(filename: str) -> tuple[Any, ...] | None:
    """Validate an /api/object-image/<filename> path segment and recover (ra, dec).

    Returns None if the filename doesn't match the expected pattern or the
    coordinates it encodes are out of range.
    """
    m = _OBJECT_IMAGE_FILENAME_RE.match(filename)
    if not m:
        return None
    ra, dec = float(m.group(1)), float(m.group(2))
    # `f'{ra:.6f}'` can round a value just under 360 up to the literal "360.000000"
    # (e.g. 359.9999997) - normalize only that exact boundary artifact back to 0.0
    # rather than rejecting a valid RA. Anything else out of range is still rejected.
    if ra == 360.0:
        ra = 0.0
    if not (0.0 <= ra < 360.0) or not (-90.0 <= dec <= 90.0):
        return None
    return ra, dec


def ensure_cached_object_image(ra: float, dec: float) -> str | None:
    """Make sure the DSS2 image for (ra, dec) exists in the on-disk cache.

    Returns the absolute local file path (downloading it first if not already cached,
    see ``download_dss_image``), or None if no server could deliver it.
    """
    local_path = os.path.join(OBJECT_IMAGE_CACHE_DIR, _object_image_filename(ra, dec))
    if os.path.isfile(local_path):
        return local_path
    if download_dss_image(ra, dec, 0.5, 400, local_path, f'ra={ra}, dec={dec}'):
        _pruner.note_write()
        return local_path
    return None


def prune_object_image_cache(max_bytes: int = OBJECT_IMAGE_CACHE_MAX_BYTES) -> int:
    """Delete the oldest cached object images once the cache outgrows *max_bytes*; return how many."""
    return prune_oldest_files(OBJECT_IMAGE_CACHE_DIR, max_bytes, 'Object image cache')


_pruner = WritePruner(lambda: prune_object_image_cache(), _PRUNE_EVERY_WRITES)


def download_dss_image(
    ra: float,
    dec: float,
    size_deg: float,
    size_px: int,
    local_path: str,
    label: str,
    timeout: float | tuple[float, float] = UPSTREAM_TIMEOUT,
) -> bool:
    """Write a DSS2 colour cut-out to *local_path*; return whether any server delivered it.

    CDS hips2fits is asked first. When it fails or is backed off, the same image is
    rendered from the HiPS tiles of each mirror in ``DSS2_HIPS_MIRRORS`` in turn. Every
    server has its own backoff, so an unreachable one is skipped at once by the next
    requests. *timeout* applies to the hips2fits request only.
    """
    url = _get_dss_image_url(ra, dec, size_deg=size_deg, size_px=size_px)
    if download_hips2fits_image(url, local_path, label, timeout=timeout):
        return True
    return _render_from_hips_mirrors(ra, dec, size_deg, size_px, local_path, label)


def _store_image(data: bytes, local_path: str) -> None:
    """Write an image to *local_path* in one step; nothing is left behind when that fails."""
    os.makedirs(os.path.dirname(local_path), exist_ok=True)
    tmp_path = f'{local_path}.tmp-{os.getpid()}-{uuid.uuid4().hex[:8]}'
    try:
        with open(tmp_path, 'wb') as f:
            f.write(data)
        _install_download(tmp_path, local_path)
    except OSError:
        with suppress(OSError):
            os.remove(tmp_path)
        raise


def _install_download(tmp_path: str, local_path: str) -> None:
    """Move a finished download from its temporary file to *local_path*.

    Two request threads can fetch the same image at once. On Linux the second rename
    simply replaces the first one; Windows refuses a rename onto a file another rename is
    replacing ("Access is denied"). The image is in place all the same, so that counts as
    done: only this copy is dropped. Any other failure is raised.
    """
    try:
        os.replace(tmp_path, local_path)
    except OSError:
        if not os.path.isfile(local_path):
            raise
        with suppress(OSError):
            os.remove(tmp_path)


def _render_from_hips_mirrors(
    ra: float, dec: float, size_deg: float, size_px: int, local_path: str, label: str
) -> bool:
    """Render the cut-out from the first DSS2 HiPS mirror that answers (atomic write)."""
    from observation import hips_cutout  # numpy/Pillow work, only needed on this fallback path

    for mirror_id, base_url in DSS2_HIPS_MIRRORS:
        service = f'hips_mirror:{mirror_id}'
        if _is_backed_off(service):
            continue
        try:
            data = hips_cutout.render_cutout(base_url, ra, dec, size_deg, size_px, timeout=_HIPS_TILE_TIMEOUT)
            _store_image(data, local_path)
        except (requests.RequestException, OSError, ValueError) as exc:
            logger.warning(f'DSS2 HiPS mirror {mirror_id} failed for {label}: {exc}')
            if _is_outage(exc):
                _trigger_backoff(service)
            continue
        _clear_backoff(service)
        logger.info(f'DSS2 image for {label} rendered from HiPS mirror {mirror_id} (hips2fits unavailable)')
        return True
    return False


def download_hips2fits_image(
    url: str, local_path: str, label: str, timeout: float | tuple[float, float] = UPSTREAM_TIMEOUT
) -> bool:
    """Download one hips2fits image to *local_path* (atomic write); return whether it succeeded.

    Shares the ``hips2fits`` backoff with every other caller: while CDS is backed off the
    call returns False at once, and a failure here backs it off for the others. *label*
    names the image in the log line; *timeout* is passed to ``requests`` as is (seconds, or
    a ``(connect, read)`` pair).
    """
    if _is_backed_off('hips2fits'):
        return False

    try:
        resp = outbound.get(url, timeout=timeout, seconds=_IMAGE_TOTAL_SECONDS, max_bytes=_IMAGE_MAX_BYTES)
        resp.raise_for_status()
        if not resp.content.startswith(_JPEG_SIGNATURE):
            raise requests.RequestException('the answer is not a JPEG image')
        _store_image(resp.content, local_path)
        _clear_backoff('hips2fits')
        return True
    except (requests.RequestException, OSError) as exc:
        logger.warning(f'Failed to cache hips2fits image for {label}: {exc}')
        if _is_outage(exc):
            _trigger_backoff('hips2fits')
        return False


# ──────────────────────────────────────────────
# Phase 3 - Localized description (Wikipedia)
# ──────────────────────────────────────────────

# Regex matching SIMBAD catalog-style designations that Wikipedia will never have
# e.g. "[LB2005] NGC 3031 X1", "[HB89] 0951+699"
_SIMBAD_CATALOG_RE = re.compile(r'^\[.*?\]')


def _is_wikipedia_candidate(term: str) -> bool:
    """Return False for terms that are SIMBAD catalog designations unlikely to exist on Wikipedia."""
    return not _SIMBAD_CATALOG_RE.match(term.strip())


def _normalize_wikipedia_term(term: str) -> str:
    """Collapse repeated whitespace in a search term before URL-encoding."""
    return ' '.join(term.split())


def _get_wikipedia_summary(search_term: str, lang: str = 'en') -> dict[str, str] | None:
    """
    Fetch a Wikipedia page summary for *search_term* in the given *lang*.

    Only languages from _ALLOWED_LANGS are accepted; others fall back to 'en'.

    Returns:
    {
        'title': str,
        'description': str,   # short tagline
        'extract': str        # paragraph summary
    }
    or None if not found.
    """
    lang = _sanitize_lang(lang)
    if _is_backed_off('wikipedia'):
        return None
    safe_term = urllib.parse.quote(_normalize_wikipedia_term(search_term), safe='')
    # Use the pre-built base URL so the hostname is never derived from user input.
    base = _WIKIPEDIA_BASES[lang]  # lang is guaranteed in _ALLOWED_LANGS after _sanitize_lang
    url = base + safe_term
    try:
        resp = outbound.get(
            url,
            timeout=REQUEST_TIMEOUT,
            headers={
                'Accept': 'application/json',
                'User-Agent': 'MyAstroBoard/1.0 (https://github.com/myastroboard/myastroboard)',
            },
        )
        if resp.status_code in (404, 403):
            _clear_backoff('wikipedia')
            return None
        resp.raise_for_status()
        _clear_backoff('wikipedia')
        data = resp.json()
        # Skip disambiguation pages - they list unrelated topics sharing the same label
        if data.get('type') == 'disambiguation':
            return None
        extract = data.get('extract', '').strip()
        if not extract:
            return None
        return {
            'title': data.get('title', ''),
            'description': data.get('description', ''),
            'extract': extract,
        }
    except requests.RequestException as exc:
        logger.warning(f'Wikipedia request failed ({lang}/{search_term}): {exc}')
        if _is_outage(exc):
            _trigger_backoff('wikipedia')
        return None


def _wikipedia_with_fallback(aliases: list[str], lang: str) -> dict[str, str] | None:
    """
    Try each term in *aliases* for the requested *lang*, then fall back to
    English if nothing is found.
    """
    for term in aliases:
        if not _is_wikipedia_candidate(term):
            continue
        result = _get_wikipedia_summary(term, lang)
        if result:
            return result
    if lang != 'en':
        for term in aliases:
            if not _is_wikipedia_candidate(term):
                continue
            result = _get_wikipedia_summary(term, 'en')
            if result:
                return result
    return None


# ──────────────────────────────────────────────
# SIMBAD identifier normalisation
# ──────────────────────────────────────────────

# Mapping from our identifier formats to the formats SIMBAD uses internally.
# SIMBAD identifiers are case-sensitive and use specific spacing conventions.
_VDB_RE = re.compile(r'^vdB\s+(\d+)$', re.I)
_SH2_RE = re.compile(r'^Sh2-(\d+)$', re.I)
_BARNARD_RE = re.compile(r'^Barnard\s+(\d+)$', re.I)
_ABELL_RE = re.compile(r'^Abell\s+(\d+)$', re.I)


def _simbad_identifier_variants(identifier: str) -> list[str]:
    """Return alternative SIMBAD-compatible identifiers to try when the primary lookup fails.

    SIMBAD uses different capitalization and spacing than our preferred names:
      vdB N    → VdB N       (different capitalisation)
      Sh2-N    → Sh 2-N      (space before "2-")
      Barnard N → B  N       (abbreviated with double space)
      Abell N  → PN A66  N   (planetary nebula catalog)
                 ACO  N      (galaxy cluster catalog)
    """
    m = _VDB_RE.match(identifier)
    if m:
        return [f'VdB {m.group(1)}']

    m = _SH2_RE.match(identifier)
    if m:
        return [f'Sh 2-{m.group(1)}']

    m = _BARNARD_RE.match(identifier)
    if m:
        return [f'B  {m.group(1)}']

    m = _ABELL_RE.match(identifier)
    if m:
        n = m.group(1)
        return [f'PN A66  {n}', f'ACO  {n}']

    return []


# ──────────────────────────────────────────────
# Public API
# ──────────────────────────────────────────────


def _translate_object_type(object_type: str, lang: str) -> str:
    """Return a localized object type using the skytonight i18n keys.

    Mirrors the frontend's strToTranslateKey + tSkyTonightType logic:
      "Open Cluster" → skytonight.type_open_cluster → "Amas ouvert" (fr)
    Falls back to the original string when the key is not found.
    """
    if not object_type or lang == 'en':
        return object_type
    from utils.i18n_utils import I18nManager

    key_suffix = re.sub(r'[^a-z0-9]+', '_', object_type.lower()).strip('_')
    i18n_key = f'skytonight.type_{key_suffix}'
    translated = I18nManager(lang).t(i18n_key)
    return object_type if translated == i18n_key else translated


def get_object_info(identifier: str, lang: str = 'en') -> dict[str, Any]:
    """
    Return full metadata for an astronomical object.

    Steps:
      1. Validate *identifier* (safe characters, max 64 chars).
      2. Resolve via SIMBAD → name, type, RA/DEC, aliases.
      3. Build the (server-cached) DSS2 image URL from RA/DEC.
      4. Fetch Wikipedia description (requested lang → English fallback).

    Returns a dict matching the feature spec:
    {
        "id": str,
        "name": str,
        "aliases": list[str],
        "type": str | None,
        "coordinates": {"ra": float, "dec": float} | None,
        "description": str | None,
        "description_title": str | None,
        "image": {"url": str, "credit": str} | None,
        "source": "simbad" | "local"  (where name, type and coordinates come from; absent on error)
    }
    """
    lang = _sanitize_lang(lang)

    if not is_safe_identifier(identifier):
        logger.warning(f'get_object_info: unsafe identifier rejected: {identifier!r}')
        return {
            'id': '',
            'name': '',
            'aliases': [],
            'type': None,
            'coordinates': None,
            'description': None,
            'description_title': None,
            'image': None,
            'error': 'invalid_identifier',
        }

    # ── Phase 1: object resolution ──────────────────
    from skytonight.skytonight_targets import get_lookup_entry as _get_local_entry

    resolved = _resolve_via_simbad(identifier)

    # When the primary lookup fails, try alternative SIMBAD identifier formats
    # (e.g. "vdB 146" → "VdB 146", "Sh2-1" → "Sh 2-1", "Barnard 1" → "B  1").
    if not resolved:
        for _variant in _simbad_identifier_variants(identifier):
            resolved = _resolve_via_simbad(_variant)
            if resolved:
                break

    # When SIMBAD has no record at all, fall back to local dataset coordinates
    # so we can still show the DSS image and Wikipedia description.
    if not resolved:
        _local_entry = _get_local_entry('alias', identifier)
        if not _local_entry:
            _local_entry = _get_local_entry('preferred', identifier)
        if _local_entry and _local_entry.get('ra_deg') is not None:
            _ra = float(_local_entry['ra_deg'])
            _dec = float(_local_entry['dec_deg'])
            _local_type = str(_local_entry.get('object_type') or '').strip()
            _preferred = str(_local_entry.get('preferred_name') or identifier).strip()
            _image = {'url': get_object_image_proxy_url(_ra, _dec), 'credit': DSS2_IMAGE_CREDIT}
            _seen: set[Any] = set()
            _search_terms: list[str] = []
            for _t in [identifier, _preferred]:
                _norm = _normalize_wikipedia_term(_t)
                if _norm not in _seen:
                    _seen.add(_norm)
                    _search_terms.append(_norm)
            _wiki = _wikipedia_with_fallback(_search_terms, lang)
            return {
                'id': _preferred,
                'name': _preferred,
                'aliases': [],
                'type': _translate_object_type(_local_type, lang),
                'coordinates': {'ra': _ra, 'dec': _dec},
                'description': _wiki.get('extract') if _wiki else None,
                'description_title': _wiki.get('title') if _wiki else None,
                'image': _image,
                'source': 'local',
            }
        return {
            'id': identifier,
            'name': identifier,
            'aliases': [],
            'type': None,
            'coordinates': None,
            'description': None,
            'description_title': None,
            'image': None,
            'error': 'not_found',
        }

    ra = resolved.get('ra')
    dec = resolved.get('dec')

    # Replace SIMBAD's raw otype_txt code (e.g. "OpC", "GlCl") with the human-readable
    # object_type from the local dataset when available - the local type matches the
    # i18n keys used by tSkyTonightType() in the frontend (e.g. "Open Cluster" →
    # skytonight.type_open_cluster → "Amas ouvert").
    _local_entry = _get_local_entry('alias', identifier)
    if not _local_entry:
        # Also try via SIMBAD main_id in case identifier was an alias
        _local_entry = _get_local_entry('alias', resolved.get('name', ''))
    local_type = str(_local_entry.get('object_type') or '').strip() if _local_entry else ''
    if local_type:
        resolved = dict(resolved, type=local_type)

    # ── Phase 2: image ──────────────────────────────
    image = None
    if ra is not None and dec is not None:
        image = {
            'url': get_object_image_proxy_url(ra, dec),
            'credit': DSS2_IMAGE_CREDIT,
        }

    # ── Phase 3: Wikipedia description ─────────────
    # Build candidate search terms: original identifier first (e.g. 'NGC 3034'
    # resolves to SIMBAD main name 'M  82' which Wikipedia rejects with a space),
    # then SIMBAD main name, then recognisable aliases.
    # Also add compact (no-space) variant for Messier-style names like 'M 82' → 'M82'.
    _seen: set[Any] = set()
    search_terms: list[str] = []
    for _t in [identifier, resolved['name']] + resolved.get('aliases', [])[:8]:
        _norm = _normalize_wikipedia_term(_t)
        if _norm not in _seen:
            _seen.add(_norm)
            search_terms.append(_norm)
        # For 'M 82' style names also try 'M82' (no space) - French Wikipedia needs it
        _compact = _norm.replace(' ', '')
        if _compact != _norm and _compact not in _seen:
            _seen.add(_compact)
            search_terms.append(_compact)
    wiki_data = _wikipedia_with_fallback(search_terms, lang)

    return {
        'id': resolved['id'],
        'name': resolved['name'],
        'aliases': resolved.get('aliases', []),
        'type': _translate_object_type(str(resolved.get('type') or ''), lang),
        'coordinates': {'ra': ra, 'dec': dec} if ra is not None else None,
        'description': wiki_data.get('extract') if wiki_data else None,
        'description_title': wiki_data.get('title') if wiki_data else None,
        'image': image,
        'source': 'simbad',
    }
