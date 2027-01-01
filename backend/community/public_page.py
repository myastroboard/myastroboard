"""What a member's public page shows to anybody, without an account.

Three switches have to be on for anything to be readable: the admin's (``public_pages_enabled``),
the member's (``profile.public_page.enabled``), and for a picture, its own. ``find_page()`` checks
the first two and is the only way in; ``gallery()`` only knows pictures that carry a public name.

Everything here is built field by field from what may be shown, never by removing fields from a
record. Left out on purpose, and never to be added: the login name, the account id, file names,
notes, any location (name, coordinates, time zone) and the Observation Log itself. Two less obvious
ones:

- times of the night. The time at which a site gets dark, day after day, gives its position away.
  So the evening conditions have no time at all, and they only change at fixed hours of the day
  (``CONDITIONS_SLOT``), not when the night of the site ends;
- a night that never gets dark, which only happens north or south enough: it reads like a night
  without a forecast.
"""

import time
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import TYPE_CHECKING, Any

from cache import cache_store
from community import members
from community.activity import TtlCache
from db import documents
from observation import achievements, astrodex
from utils import app_settings, user_identity
from utils.auth import user_manager
from utils.json_values import finite_number
from utils.lru_cache import LruCache
from utils.repo_config import get_locations_for_user
from utils.striped_locks import StripedLocks
from weather.week_outlook import GOOD_SCORE, current_outlook

if TYPE_CHECKING:
    from utils.auth import User

GALLERY_LIMIT = 60
CONDITIONS_SLOT = timedelta(hours=6)
# Out of 10. From this score up a night is fair; good starts at GOOD_SCORE
_FAIR_SCORE = 4
_UNRATED_VERDICTS = frozenset({'no_darkness', 'no_data'})

# The figures read the whole log and Astrodex of the member: made again at most this often
_FIGURES_SECONDS = 600.0

_galleries = LruCache(64)  # user id -> (revision of the Astrodex store, pictures)
_figures = TtlCache(ttl=_FIGURES_SECONDS, max_entries=64)
_conditions = LruCache(64)  # (location id, slot) -> conditions
_making = StripedLocks(16)


@dataclass(frozen=True)
class PublicPage:
    """A page that is open. ``user`` is for the functions below, never for a template."""

    user: User
    settings: dict[str, Any]

    @property
    def slug(self) -> str:
        return self.settings['slug']

    @property
    def title(self) -> str:
        """Its own title, else its address: the names used inside the instance stay there."""
        return self.settings['title'] or self.slug

    def shows(self, block: str) -> bool:
        return self.settings[f'show_{block}'] is True


@dataclass(frozen=True)
class PublicPicture:
    """A picture of the gallery. ``path`` is for the route that reduces it, never for a template."""

    public_id: str
    object_name: str
    day: str
    minutes: float | None
    path: str


def clear_caches() -> None:
    """Forget what was prepared for the pages (tests)."""
    _galleries.clear()
    _figures.clear()
    _conditions.clear()


def find_page(slug: str) -> PublicPage | None:
    """The open page at this address. None whatever the reason, so that all reasons look the same."""
    if not app_settings.public_pages_enabled():
        return None
    user = user_manager.get_user_by_public_slug(slug)
    # An account that lost the right to write can no longer manage its page either
    if user is None or not user.can_write():
        return None
    settings = user_identity.sanitize_profile(user.profile)['public_page']
    return PublicPage(user, settings) if settings['enabled'] and settings['slug'] == slug else None


# --- Gallery -------------------------------------------------------------------------------


def gallery_allowed(config: dict[str, Any]) -> bool:
    """In private Astrodex mode no picture is shown to anybody but its owner, here included."""
    return not (config.get('astrodex') or {}).get('private', False)


def _iso_day(value: Any) -> str:
    """The day a text starts with, '' when it does not start with one."""
    text = value[:10] if isinstance(value, str) else ''
    try:
        return date.fromisoformat(text).isoformat()
    except ValueError:
        return ''


def _public_pictures(user_id: str) -> tuple[PublicPicture, ...]:
    found: list[tuple[str, str, PublicPicture]] = []
    for item in astrodex.load_user_astrodex(user_id).get('items', []):
        for picture in item['pictures']:
            public_id = picture.get(astrodex.PUBLIC_ID_FIELD)
            path = astrodex.picture_file_path(user_id, picture.get('filename')) if public_id else None
            if path is None:
                continue
            minutes = finite_number(picture.get('integration_minutes'))
            day = _iso_day(picture.get('date'))
            found.append(
                (
                    day,
                    picture.get('created_at') or '',
                    PublicPicture(public_id, item['name'], day, minutes if minutes and minutes > 0 else None, path),
                )
            )
    found.sort(key=lambda entry: entry[:2], reverse=True)
    return tuple(picture for _day, _created, picture in found[:GALLERY_LIMIT])


def gallery(page: PublicPage, config: dict[str, Any]) -> tuple[PublicPicture, ...]:
    """The pictures the member marked as public, newest observation first.

    Read again as soon as any Astrodex changes, in any process: a picture that was withdrawn is gone
    from the next request on.
    """
    if not page.shows('gallery') or not gallery_allowed(config):
        return ()
    user_id = str(page.user.user_id)
    revision = documents.kind_revision(astrodex.ASTRODEX_KIND)
    kept = _galleries.get(user_id)
    if kept is None or kept[0] != revision:
        kept = _galleries.put(user_id, (revision, _public_pictures(user_id)))
    return kept[1]


# --- Figures, badges, equipment ------------------------------------------------------------


def _highest_badges(badges: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The highest badge of each family, without the day it was earned."""
    highest: dict[str, dict[str, Any]] = {}
    for badge in badges:
        kept = highest.get(badge['family'])
        if kept is None or badge['tier'] > kept['tier']:
            highest[badge['family']] = badge
    return [
        {key: badge[key] for key in ('id', 'rule', 'icon', 'tier', 'catalogue', 'target', 'complete_catalogue')}
        for badge in highest.values()
    ]


def _member_figures(user: User, location_bortle: dict[str, Any]) -> dict[str, Any]:
    """The figures, badges and equipment names of a member, kept for a few minutes."""
    user_id = str(user.user_id)
    kept = _figures.get(user_id, time.monotonic())
    if kept is not None:
        return kept
    with _making(user_id):
        kept = _figures.get(user_id, time.monotonic())  # made by another request meanwhile
        if kept is None:
            facts = members.load_member_data(user, location_bortle)['facts']
            totals = achievements.catalogue_totals()
            stats = members.stats_block(facts, totals)
            kept = {
                'stats': {key: stats[key] for key in ('objects', 'integration_minutes', 'nights', 'constellations')}
                | {
                    'catalogues': [
                        {key: row[key] for key in ('catalogue', 'captured', 'total')} for row in stats['catalogues']
                    ]
                },
                'badges': _highest_badges(members.earned_badges(facts, totals)),
                'equipment': members.equipment_block(user_id),
            }
            _figures.put(user_id, kept, time.monotonic())
    return kept


# --- Conditions ----------------------------------------------------------------------------


def _slot_start(now: datetime) -> datetime:
    seconds = int(CONDITIONS_SLOT.total_seconds())
    return datetime.fromtimestamp(int(now.timestamp()) // seconds * seconds, UTC)


def _evening(location_id: str, slot: datetime) -> dict[str, Any] | None:
    """Tonight in three rounded values, from what the scheduler already computed; None without it."""
    outlook = current_outlook(cache_store.load_location_cache('week_outlook', location_id).get('data'), slot)
    if not outlook or not outlook['nights']:
        return None
    night = outlook['nights'][0]
    rated = night.get('available') and night['verdict'] not in _UNRATED_VERDICTS
    score = round(night['score']) if rated else None
    moon = (cache_store.load_location_cache('moon_report', location_id).get('data') or {}).get('moon') or {}
    return {
        'score': score,
        'level': None
        if score is None
        else 'good'
        if score >= GOOD_SCORE
        else 'fair'
        if score >= _FAIR_SCORE
        else 'poor',
        'verdict': night['verdict'] if rated else None,
        'moon_phase': str(moon.get('phase_name') or ''),
        'moon_illumination': round(night['moon_illumination_percent']),
    }


def conditions(page: PublicPage, config: dict[str, Any], now: datetime | None = None) -> dict[str, Any] | None:
    """The evening at the site the member chose, None when it is not shown or not known.

    A site that is no longer available to the member is not shown either.
    """
    location_id = page.settings['location_id']
    if not page.shows('conditions') or not location_id:
        return None
    if all(location.get('id') != location_id for location in get_locations_for_user(config, page.user)):
        return None
    slot = _slot_start(now or datetime.now(UTC))
    kept = _conditions.get((location_id, slot))
    if kept is None:
        kept = _evening(location_id, slot)
        if kept is not None:
            _conditions.put((location_id, slot), kept)
    return kept


# --- AllSky camera -------------------------------------------------------------------------


def allsky_camera(config: dict[str, Any]) -> dict[str, Any] | None:
    """The settings of the AllSky connector when the admin lets public pages show its picture."""
    camera = (config.get('connectors') or {}).get('allsky') or {}
    return camera if app_settings.public_allsky_allowed() and camera.get('enabled') and camera.get('url') else None


# --- The page ------------------------------------------------------------------------------


def build_blocks(page: PublicPage, config: dict[str, Any], location_bortle: dict[str, Any]) -> dict[str, Any]:
    """The blocks of the page that are on and have something to show."""
    blocks: dict[str, Any] = {
        'gallery': gallery(page, config),
        'conditions': conditions(page, config),
        'allsky': page.shows('allsky') and allsky_camera(config) is not None,
    }
    shown = [block for block in ('stats', 'badges', 'equipment') if page.shows(block)]
    if (getattr(page.user, 'preferences', None) or {}).get('achievements_enabled') is False:
        shown = [block for block in shown if block != 'badges']
    if shown:
        figures = _member_figures(page.user, location_bortle)
        blocks.update({block: figures[block] for block in shown})
        if 'stats' in blocks and not blocks['stats']['objects']:
            del blocks['stats']
    return {name: content for name, content in blocks.items() if content}
