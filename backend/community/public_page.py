"""What a member's public page shows to anybody, without an account.

Two switches have to be on for anything to be readable: the admin's (``public_pages_enabled``) and the
member's (``profile.public_page.enabled``). ``find_page()`` checks both and is the only way in. An open
page shows every picture of the member but the ones they excluded (``community/public_gallery.py``);
the other blocks are off until they turn them on.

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
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

from cache import cache_store
from community import members, public_gallery
from community.activity import TtlCache
from community.public_gallery import PublicPicture
from observation import achievements
from utils import app_settings, user_identity
from utils.auth import user_manager
from utils.lru_cache import LruCache
from utils.repo_config import get_locations_for_user
from utils.striped_locks import StripedLocks
from weather.week_outlook import GOOD_SCORE, current_outlook

if TYPE_CHECKING:
    from utils.auth import User

CONDITIONS_SLOT = timedelta(hours=6)
# Out of 10. From this score up a night is fair; good starts at GOOD_SCORE
_FAIR_SCORE = 4
_UNRATED_VERDICTS = frozenset({'no_darkness', 'no_data'})

# The figures read the whole log and Astrodex of the member: made again at most this often
_FIGURES_SECONDS = 600.0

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


def clear_caches() -> None:
    """Forget what was prepared for the pages (tests)."""
    public_gallery.clear_cache()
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


def _shows_pictures(page: PublicPage, config: dict[str, Any]) -> bool:
    return page.shows('gallery') and gallery_allowed(config)


def gallery(page: PublicPage, config: dict[str, Any]) -> tuple[PublicPicture, ...]:
    """The pictures of the page, newest observation first: all of them except the excluded ones."""
    return public_gallery.pictures_of(str(page.user.user_id)) if _shows_pictures(page, config) else ()


def find_picture(page: PublicPage, config: dict[str, Any], public_id: str) -> PublicPicture | None:
    """The picture visitors know by this name, None when the page does not show it."""
    return public_gallery.find_picture(str(page.user.user_id), public_id) if _shows_pictures(page, config) else None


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


# --- The page ------------------------------------------------------------------------------


def build_blocks(page: PublicPage, config: dict[str, Any], location_bortle: dict[str, Any]) -> dict[str, Any]:
    """The blocks of the page that are on and have something to show."""
    blocks: dict[str, Any] = {
        'gallery': gallery(page, config),
        'conditions': conditions(page, config),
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
