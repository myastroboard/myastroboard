"""The pictures of a public page: which ones, under which name, in which order.

An open page shows every picture of its member except the ones they excluded
(``astrodex.PUBLIC_EXCLUDED_FIELD``). Whether the page is open at all is decided in
``community/public_page.py``, the only caller.

Two rules, next to the ones of that module:

- a picture is known to visitors by a name made from its record with the secret key of the instance.
  Nothing is written for it, and neither the record nor its file can be found from it;
- what a visitor asks for (type, constellation, order) is only ever compared with what the pictures
  hold. A value that matches nothing is dropped, so no text from an address reaches the page.
"""

import hashlib
import hmac
import re
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date
from typing import Any

from db import documents
from observation import astrodex
from observation.achievements import (
    CLASS_CLUSTER,
    CLASS_COMET,
    CLASS_GALAXY,
    CLASS_MOON,
    CLASS_NEBULA,
    CLASS_OTHER,
    CLASS_PLANET,
    CLASS_STAR,
    CLASS_SUN,
    classify_object,
)
from utils.app_settings import load_or_generate_secret_key
from utils.constellation_names import full_constellation_name
from utils.i18n_utils import I18nManager, text_key
from utils.json_values import finite_number
from utils.lru_cache import LruCache
from utils.natural_order import natural_key

# The most recent pictures. Far more than a member has: what a request reads and sorts stays bounded
GALLERY_LIMIT = 1000
PAGE_SIZE = 24

NEWEST, OLDEST, LONGEST, BEST, BY_NAME = 'newest', 'oldest', 'longest', 'best', 'name'

# In the order they are offered
_KINDS = (
    CLASS_GALAXY,
    CLASS_NEBULA,
    CLASS_CLUSTER,
    CLASS_STAR,
    CLASS_COMET,
    CLASS_PLANET,
    CLASS_MOON,
    CLASS_SUN,
    CLASS_OTHER,
)
_PUBLIC_NAME = re.compile(r'[0-9a-f]{16}')


@dataclass(frozen=True)
class PublicPicture:
    """A picture of the gallery. ``path`` is for the route that reduces it, never for a template.

    ``kind`` is the class of the object and ``constellation`` its translation key; ``type_key`` is the
    translation key of its type. Each is '' when it is not one the application knows: these are free
    text in an Astrodex. ``rating`` only serves to sort.
    """

    public_id: str
    object_name: str
    day: str
    minutes: float | None
    path: str
    kind: str = ''
    type_key: str = ''
    constellation: str = ''
    rating: float | None = None


@dataclass(frozen=True)
class GalleryView:
    """A part of the gallery: what was asked for, as it was understood, and what it gives."""

    pictures: tuple[PublicPicture, ...]
    kind: str
    constellation: str
    sort: str
    page: int
    pages: int
    found: int  # with the filters
    total: int  # without them
    kinds: dict[str, int]  # the choices left, and how many pictures each one gives
    constellations: dict[str, int]
    sorts: tuple[str, ...]


_galleries = LruCache(64)  # user id -> (revision of the Astrodex store, pictures, the same by name)


def clear_cache() -> None:
    _galleries.clear()


def is_public_name(value: Any) -> bool:
    """Whether ``value`` has the form of the name of a picture."""
    return isinstance(value, str) and _PUBLIC_NAME.fullmatch(value) is not None


def _public_name(key: bytes, user_id: str, picture: dict[str, Any]) -> str:
    record = f'public-picture:{user_id}:{picture.get("id")}:{picture.get("filename")}'
    return hmac.new(key, record.encode(), hashlib.sha256).hexdigest()[:16]


def _iso_day(value: Any) -> str:
    """The day a text starts with, '' when it does not start with one."""
    text = value[:10] if isinstance(value, str) else ''
    try:
        return date.fromisoformat(text).isoformat()
    except ValueError:
        return ''


def _positive(value: Any) -> float | None:
    number = finite_number(value)
    return number if number and number > 0 else None


def _read_pictures(user_id: str) -> tuple[PublicPicture, ...]:
    texts = I18nManager()
    constellations = texts.get_namespace('constellations')
    types = texts.get_namespace('skytonight')
    key = load_or_generate_secret_key().encode()
    found: list[tuple[str, str, PublicPicture]] = []
    for item in astrodex.load_user_astrodex(user_id).get('items', []):
        type_key = f'type_{text_key(item.get("type") or "")}'
        constellation = text_key(full_constellation_name(item.get('constellation')))
        about_object = {
            'kind': classify_object(item.get('type'), name=item['name']),
            'type_key': f'skytonight.{type_key}' if type_key in types else '',
            'constellation': constellation if constellation in constellations else '',
        }
        for picture in item['pictures']:
            path = astrodex.picture_file_path(user_id, picture.get('filename'))
            if path is None or picture.get(astrodex.PUBLIC_EXCLUDED_FIELD):
                continue
            day = _iso_day(picture.get('date'))
            shown = PublicPicture(
                public_id=_public_name(key, user_id, picture),
                object_name=item['name'],
                day=day,
                minutes=_positive(picture.get('integration_minutes')),
                path=path,
                rating=_positive(picture.get('rating')),
                **about_object,
            )
            found.append((day, picture.get('created_at') or '', shown))
    found.sort(key=lambda entry: entry[:2], reverse=True)
    return tuple(picture for _day, _created, picture in found[:GALLERY_LIMIT])


def _gallery(user_id: str) -> tuple[tuple[PublicPicture, ...], dict[str, PublicPicture]]:
    revision = documents.kind_revision(astrodex.ASTRODEX_KIND)
    kept = _galleries.get(user_id)
    if kept is None or kept[0] != revision:
        pictures = _read_pictures(user_id)
        kept = _galleries.put(user_id, (revision, pictures, {picture.public_id: picture for picture in pictures}))
    return kept[1], kept[2]


def pictures_of(user_id: str) -> tuple[PublicPicture, ...]:
    """The pictures the member did not exclude, newest observation first.

    Read again as soon as any Astrodex changes, in any process: a picture that is excluded is gone from
    the next request on.
    """
    return _gallery(user_id)[0]


def find_picture(user_id: str, public_id: str) -> PublicPicture | None:
    """The picture visitors know by this name, None when there is none or when it is excluded."""
    return _gallery(user_id)[1].get(public_id) if is_public_name(public_id) else None


# The newest first is how the pictures come, and these sorts keep it between two that are equal.
# What has no value to compare comes last.
_ORDERS: dict[str, Callable[[PublicPicture], Any]] = {
    OLDEST: lambda picture: (not picture.day, picture.day),
    LONGEST: lambda picture: -(picture.minutes or 0),
    BEST: lambda picture: -(picture.rating or 0),
    BY_NAME: lambda picture: natural_key(picture.object_name),
}


def view(
    pictures: tuple[PublicPicture, ...], kind: str = '', constellation: str = '', sort: str = NEWEST, page: int = 1
) -> GalleryView:
    """One page of the gallery, filtered and sorted.

    The choices offered for one filter take the other into account, so none of them is a dead end.
    """
    kind = kind if any(picture.kind == kind for picture in pictures) else ''
    constellation = constellation if any(picture.constellation == constellation for picture in pictures) else ''
    of_kind = [picture for picture in pictures if kind in ('', picture.kind)]
    in_constellation = [picture for picture in pictures if constellation in ('', picture.constellation)]
    found = [picture for picture in of_kind if constellation in ('', picture.constellation)]

    kinds = Counter(picture.kind for picture in in_constellation)

    sorts = [NEWEST, OLDEST]
    if any(picture.minutes for picture in pictures):
        sorts.append(LONGEST)
    if any(picture.rating for picture in pictures):
        sorts.append(BEST)
    sorts.append(BY_NAME)
    sort = sort if sort in sorts else NEWEST
    if sort in _ORDERS:
        found.sort(key=_ORDERS[sort])

    pages = max(1, -(-len(found) // PAGE_SIZE))
    page = min(max(page, 1), pages)
    return GalleryView(
        pictures=tuple(found[(page - 1) * PAGE_SIZE : page * PAGE_SIZE]),
        kind=kind,
        constellation=constellation,
        sort=sort,
        page=page,
        pages=pages,
        found=len(found),
        total=len(pictures),
        kinds={known: kinds[known] for known in _KINDS if kinds[known]},
        constellations=dict(Counter(picture.constellation for picture in of_kind if picture.constellation)),
        sorts=tuple(sorts),
    )
