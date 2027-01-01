"""New supernovae, novae and other objects that appeared in the sky: which ones are shown, and for how long.

The Transient Name Server announces about a hundred objects a day, nearly all out of reach of an
amateur telescope. This module keeps the few that matter here and holds them as one global list (the
discoveries do not depend on the place): bright when they were found, or seen on a galaxy of our
catalogues. Where and when each one is visible is computed per place by
:mod:`skytonight.transients_tonight`.

Nothing here is written by hand and nothing stays by itself: an object leaves the list a few weeks
after its discovery, even when the TNS cannot be reached anymore. The magnitude is the one of the
discovery, always given with its date: the list of the TNS has no later measure, and none is guessed.
"""

import math
import re
import time
from collections.abc import Iterable
from datetime import UTC, date, datetime, timedelta
from typing import Any

import numpy as np
import requests
from astropy.coordinates import SkyCoord, get_constellation

from cache import cache_store
from skytonight import tns_client
from skytonight.skytonight_models import SkyTonightCoordinates, SkyTonightTarget
from skytonight.skytonight_targets import TRANSIENT_NAME, load_targets_dataset
from skytonight.tns_client import TnsRow
from utils import fix_astropy_constellation_name
from utils.constants import CACHE_TTL_TRANSIENTS
from utils.logging_config import get_logger

logger = get_logger(__name__)

CACHE_NAME = 'transients'
CATEGORY = 'transients'
CATALOGUE = 'TNS'
ID_PREFIX = 'transient-'

SUPERNOVA = 'supernova'
NOVA = 'nova'
CATACLYSMIC = 'cataclysmic'
TIDAL_DISRUPTION = 'tidal_disruption'
OTHER = 'other'
UNCLASSIFIED = 'unclassified'

# Days an object stays after its discovery. A supernova fades over months, a dwarf nova over days;
# an object nobody has identified after a month was most likely nothing of interest.
_SHOWN_DAYS = {SUPERNOVA: 90, NOVA: 90, TIDAL_DISRUPTION: 90, CATACLYSMIC: 30, OTHER: 30, UNCLASSIFIED: 30}
_LONGEST_SHOWN_DAYS = max(_SHOWN_DAYS.values())

OBJECT_TYPES = {
    SUPERNOVA: 'Supernova',
    NOVA: 'Nova',
    CATACLYSMIC: 'Cataclysmic Variable',
    TIDAL_DISRUPTION: 'Tidal Disruption Event',
    OTHER: 'Transient',
    UNCLASSIFIED: 'Unclassified Transient',
}

# What the TNS lists and is not something new to see: active galaxies, radio bursts, known variable stars
_NOT_SHOWN = frozenset({'agn', 'blazar', 'frb', 'galaxy', 'light-echo', 'm dwarf', 'qso', 'std-spec', 'varstar'})
_NOT_SHOWN_PREFIXES = frozenset({'FRB'})

# Magnitude at discovery: bright by itself, or reachable with a long exposure on a galaxy worth a picture
BRIGHT_MAGNITUDE = 17.0
ON_GALAXY_MAGNITUDE = 19.5
# Supernovae closer than about 70 million light-years become brighter than magnitude 15 in most cases,
# however faint they were when found
NEARBY_REDSHIFT = 0.005

_GALAXY_TYPES = frozenset({'Galaxy', 'Galaxy Pair', 'Galaxy Duo', 'Galaxy Triplet'})
# A galaxy that would be wider than this at the distance of the object is in front of it
_WIDEST_GALAXY_MPC = 0.2
_HUBBLE_DISTANCE_MPC = 299792.458 / 70.0

# Beyond that many missing days, the whole list is less work than the days one by one
_MOST_MISSING_DAYS = 5
# Objects withdrawn or renamed by the TNS are only noticed in the whole list
_WHOLE_LIST_EVERY_DAYS = 30
# The list is written once a day: older than this, it is shown with a warning
_STALE_AFTER_DAYS = 3

OFF, PENDING, READY = 'off', 'pending', 'ready'
REFUSED, UNREACHABLE, UNREADABLE = 'refused', 'unreachable', 'unreadable'


_EMPTY: dict[str, Any] = {
    'through': None,
    'whole_list_on': None,
    'with_galaxies': False,
    'failure': None,
    'objects': [],
}


class UpdateFailed(RuntimeError):
    """The list could not be updated; what was known before is still there."""


# --- What is kept --------------------------------------------------------------------------


def kind_of(row: TnsRow) -> str | None:
    """What sort of object this is, None for one that is never shown."""
    kind = row.type.lower()
    if row.prefix in _NOT_SHOWN_PREFIXES or kind in _NOT_SHOWN:
        return None
    if kind in ('', 'na/unknown'):
        return UNCLASSIFIED
    if kind.startswith(('sn', 'slsn')):
        return SUPERNOVA
    if re.search(r'\bnova\b', kind):
        return NOVA
    if kind == 'cv':
        return CATACLYSMIC
    return TIDAL_DISRUPTION if kind.startswith('tde') else OTHER


class _Galaxies:
    """The galaxies of our catalogues whose size is known, to find the one an object is seen on."""

    def __init__(self) -> None:
        self._targets = [
            target
            for target in load_targets_dataset().get('targets', [])
            if target.object_type in _GALAXY_TYPES and target.size_arcmin and target.coordinates is not None
        ]
        ra = np.radians([target.coordinates.ra_hours * 15.0 for target in self._targets])
        dec = np.radians([target.coordinates.dec_degrees for target in self._targets])
        self._vectors = np.stack([np.cos(dec) * np.cos(ra), np.cos(dec) * np.sin(ra), np.sin(dec)], axis=-1)
        self._radii = np.radians([target.size_arcmin / 120.0 for target in self._targets])

    def __len__(self) -> int:
        return len(self._targets)

    def holding(self, row: TnsRow) -> SkyTonightTarget | None:
        """The galaxy the object is seen on, unless its redshift puts it far behind."""
        if not self._targets:
            return None
        ra, dec = math.radians(row.ra_deg), math.radians(row.dec_deg)
        direction = np.array([math.cos(dec) * math.cos(ra), math.cos(dec) * math.sin(ra), math.sin(dec)])
        # Half the chord: exact down to the smallest angles, where an arc cosine is not
        separations = 2.0 * np.arcsin(np.clip(np.linalg.norm(self._vectors - direction, axis=1) / 2.0, 0.0, 1.0))
        ratios = separations / self._radii
        nearest = int(np.argmin(ratios))
        if ratios[nearest] > 1.0:
            return None
        width_mpc = 2.0 * float(self._radii[nearest]) * max(row.redshift or 0.0, 0.0) * _HUBBLE_DISTANCE_MPC
        return self._targets[nearest] if width_mpc <= _WIDEST_GALAXY_MPC else None


def _object(row: TnsRow, galaxies: _Galaxies) -> dict[str, Any] | None:
    """The entry of the list for this object, None when it is out of reach or of no interest here."""
    kind = kind_of(row)
    if kind is None or row.magnitude is None or row.magnitude > ON_GALAXY_MAGNITUDE:
        return None
    nearby = kind == SUPERNOVA and row.redshift is not None and 0.0 < row.redshift <= NEARBY_REDSHIFT
    galaxy = galaxies.holding(row)
    if row.magnitude > BRIGHT_MAGNITUDE and galaxy is None and not nearby:
        return None
    return {
        'id': f'{ID_PREFIX}{row.name.lower()}',
        'name': f'{row.prefix} {row.name}',
        'page': row.name,
        'kind': kind,
        'type': row.type,
        'redshift': row.redshift,
        'ra_hours': row.ra_deg / 15.0,
        'dec_degrees': row.dec_deg,
        'discovered': row.discovered.isoformat(timespec='minutes'),
        'magnitude': round(row.magnitude, 1),
        'filter': row.filter,
        'galaxy': galaxy.preferred_name if galaxy else '',
        'nearby': nearby,
        'other_names': row.other_names,
        'constellation': '',
    }


def _name_constellations(objects: Iterable[dict[str, Any]]) -> None:
    missing = [item for item in objects if not item['constellation']]
    if not missing:
        return
    positions = SkyCoord(
        ra=[item['ra_hours'] * 15.0 for item in missing], dec=[item['dec_degrees'] for item in missing], unit='deg'
    )
    for item, name in zip(missing, np.atleast_1d(get_constellation(positions)), strict=True):
        item['constellation'] = fix_astropy_constellation_name(str(name))


def _merge(
    objects: dict[str, dict[str, Any]], rows: Iterable[TnsRow], known: dict[str, dict[str, Any]], galaxies: _Galaxies
) -> None:
    """Bring ``objects`` up to date with ``rows``. ``known`` is the list as it was before.

    ``news_at`` is when an object became worth telling about: when it was announced, or when a
    spectrum told what it is.
    """
    for row in rows:
        key = f'{ID_PREFIX}{row.name.lower()}'
        item = _object(row, galaxies)
        if item is None:
            # Its type is known now, and it is an active galaxy or a variable star
            objects.pop(key, None)
            continue
        before = known.get(key)
        news = row.modified if known else row.reported
        if before is not None:
            if before['kind'] != UNCLASSIFIED or item['kind'] == UNCLASSIFIED:
                news = datetime.fromisoformat(before['news_at'])
            if (before['ra_hours'], before['dec_degrees']) == (item['ra_hours'], item['dec_degrees']):
                item['constellation'] = before['constellation']
        objects[key] = {**item, 'news_at': news.isoformat(timespec='minutes')}


# --- Updating ------------------------------------------------------------------------------


def _day(value: Any) -> date | None:
    try:
        return date.fromisoformat(value) if isinstance(value, str) else None
    except ValueError:
        return None


def _updated(stored: dict[str, Any], contact_name: str, now: datetime) -> dict[str, Any]:
    """The list with everything the TNS published since ``stored``. Raises what the client raises."""
    today = now.astimezone(UTC).date()
    yesterday = today - timedelta(days=1)
    since = today - timedelta(days=_LONGEST_SHOWN_DAYS)
    known = {item['id']: item for item in stored.get('objects', [])}
    galaxies = _Galaxies()
    through, whole_list_on = _day(stored.get('through')), _day(stored.get('whole_list_on'))

    objects = dict(known)
    # Our own catalogues may not have been there yet when the last whole list was read
    galaxies_came = len(galaxies) > 0 and not stored.get('with_galaxies')
    whole_list = (
        through is None
        or whole_list_on is None
        or galaxies_came
        or (today - whole_list_on).days >= _WHOLE_LIST_EVERY_DAYS
        or (yesterday - through).days > _MOST_MISSING_DAYS
    )
    if through is not None and not whole_list:
        for day in tns_client.days_between(through + timedelta(days=1), yesterday):
            content = tns_client.download_day(day, contact_name)
            if content is None:
                # Yesterday is published shortly after midnight; an older day will not come back
                whole_list = day < yesterday
                break
            written_for, rows = tns_client.read_rows(content, since)
            if written_for != day:
                raise ValueError('The TNS sent the changes of another day')
            _merge(objects, rows, known, galaxies)
            through = day
    if whole_list:
        written_for, rows = tns_client.read_rows(tns_client.download_list(contact_name), since)
        if written_for is None:
            raise ValueError('The list of the TNS has no date')
        objects = {}
        _merge(objects, rows, known, galaxies)
        # Written just after midnight: it holds the day before in full
        through, whole_list_on = written_for - timedelta(days=1), today

    kept = [item for item in objects.values() if item['discovered'][:10] >= since.isoformat()]
    _name_constellations(kept)
    return {
        'through': through.isoformat() if through else None,
        'whole_list_on': whole_list_on.isoformat() if whole_list_on else None,
        'with_galaxies': len(galaxies) > 0,
        'failure': None,
        'objects': sorted(kept, key=lambda item: item['discovered'], reverse=True),
    }


def _store(data: dict[str, Any] | None, timestamp: float) -> None:
    cache_store._transients_cache['data'] = data
    cache_store._transients_cache['timestamp'] = timestamp
    cache_store.update_shared_cache_entry(CACHE_NAME, data, timestamp)


def update(now: datetime | None = None) -> None:
    """Read what is new at the TNS (cache job). Raises ``UpdateFailed``, and then waits for the next turn.

    The failure is stored with the list, so the TNS is not asked again every few minutes.
    """
    contact_name = tns_client.contact_name()
    if not contact_name:
        return
    stored: dict[str, Any] = (cache_store.load_shared_cache_entry(CACHE_NAME) or {}).get('data') or {}
    try:
        data = _updated(stored, contact_name, now or datetime.now(UTC))
    except (requests.RequestException, ValueError) as error:
        failure = UNREADABLE
        if isinstance(error, requests.RequestException):
            failure = REFUSED if isinstance(error, tns_client.TnsRefused) else UNREACHABLE
        _store({**_EMPTY, **stored, 'failure': failure}, time.time())
        raise UpdateFailed(f'The list of transients was not updated: {error}') from error
    if tns_client.contact_name():
        _store(data, time.time())
        logger.info(f"Transients: {len(data['objects'])} objects, through {data['through']}")


def contact_name_changed(name: str) -> None:
    """Another name was given to the TNS: read the list with it at the next turn, or forget it without one."""
    if not name:
        _store(None, 0.0)
        return
    shared = cache_store.load_shared_cache_entry(CACHE_NAME)
    if shared and shared.get('data'):
        _store(shared['data'], 0.0)


# --- Reading -------------------------------------------------------------------------------


def _stored() -> dict[str, Any] | None:
    entry = cache_store._transients_cache
    if not cache_store.is_cache_valid(entry, CACHE_TTL_TRANSIENTS):
        cache_store.sync_cache_from_shared(CACHE_NAME, entry)
    data = entry['data']
    return data if isinstance(data, dict) else None


def is_enabled() -> bool:
    return bool(tns_client.contact_name())


def current(now: datetime | None = None) -> dict[str, Any]:
    """``{'state', 'through', 'stale', 'failure', 'objects'}`` of today, the last discovery first."""
    if not is_enabled():
        return {'state': OFF, 'through': None, 'stale': False, 'failure': None, 'objects': []}
    data = _stored()
    if data is None or data['through'] is None:
        failure = data['failure'] if data else None
        return {'state': PENDING, 'through': None, 'stale': False, 'failure': failure, 'objects': []}
    today = (now or datetime.now(UTC)).astimezone(UTC).date()
    through = date.fromisoformat(data['through'])
    return {
        'state': READY,
        'through': data['through'],
        'stale': (today - through).days > _STALE_AFTER_DAYS,
        'failure': data['failure'],
        'objects': [item for item in data['objects'] if _age_days(item, today) <= _SHOWN_DAYS[item['kind']]],
    }


def _age_days(item: dict[str, Any], today: date) -> int:
    return (today - date.fromisoformat(item['discovered'][:10])).days


def as_target(item: dict[str, Any]) -> SkyTonightTarget:
    """The object as the rest of SkyTonight knows its targets."""
    return SkyTonightTarget(
        target_id=item['id'],
        category=CATEGORY,
        object_type=OBJECT_TYPES[item['kind']],
        preferred_name=item['name'],
        catalogue_names={CATALOGUE: item['name']},
        constellation=item['constellation'],
        magnitude=item['magnitude'],
        coordinates=SkyTonightCoordinates(ra_hours=item['ra_hours'], dec_degrees=item['dec_degrees']),
        source_catalogues=[CATALOGUE],
    )


def find(identifier: Any) -> SkyTonightTarget | None:
    """The object named ``SN 2026abc``, ``AT2026abc`` or ``transient-2026abc``, None for anything else.

    It is found under both prefixes: an ``AT`` becomes an ``SN`` once a spectrum confirms it.
    """
    match = TRANSIENT_NAME.fullmatch(identifier.strip()) if isinstance(identifier, str) else None
    if match is None:
        return None
    wanted = f'{ID_PREFIX}{match[1].lower()}'
    return next((as_target(item) for item in current()['objects'] if item['id'] == wanted), None)
