"""Public pages Blueprint. Routes: /u/<slug>, its pictures, and the widget for other web sites

The only part of the application, with the sign-in page, that anybody can read. Rules kept here
(what may be shown at all is decided in ``community/public_page.py``):

- no session: nothing here reads it or sets a cookie, so a member signed in gets the same answer
  as a stranger;
- one answer for everything that is not shown: a page that does not exist, that its owner closed
  or that the admin does not allow are the same 404;
- a visitor only gets pictures drawn again at a reduced size, never a file as it was sent;
- a visitor costs little: limited requests, a tighter limit for previews that have to be made, and
  no request to another service;
- no script on the pages, and a policy that refuses any (``utils/response_headers.py``);
- no picture address ends like a file (``.webp``): a reverse proxy told to cache "assets" goes by
  the end of the address, ignores ``Cache-Control``, and would keep showing a withdrawn picture.

The settings of a page are on the other side of the sign-in: ``blueprints/public_page_settings.py``.
"""

from datetime import date
from typing import Any
from urllib.parse import urlencode

from flask import Blueprint, Response, render_template, request

from blueprints.progress import _location_bortle
from community import public_gallery, public_page
from community.public_gallery import PublicPicture
from utils import app_settings
from utils.i18n_utils import DEFAULT_LANGUAGE, LANGUAGE_NAMES, SUPPORTED_LANGUAGES, I18nManager, text_key
from utils.image_thumbnails import PREVIEW_SIZES, THUMBNAIL_MIMETYPE, ready_thumbnail, thumbnail_bytes
from utils.ingress import external_base_url
from utils.logging_config import get_logger
from utils.rate_limit import SlidingWindowCounter, client_network
from utils.repo_config import load_config
from utils.txtconf_loader import get_repo_version

logger = get_logger(__name__)

public_page_bp = Blueprint('public_page', __name__, url_prefix='/u')

# A page with its pictures is about 35 requests. Visitors behind a proxy that is not declared in the
# settings count as one, so the limit is well above what one of them needs.
_requests = SlidingWindowCounter(max_events=600, window_seconds=60)
# Making a preview decodes a whole photograph. Made once, it is kept in memory: only a first visit,
# or somebody trying to keep the server busy, asks for many.
_previews = SlidingWindowCounter(max_events=300, window_seconds=600)
_all_previews = SlidingWindowCounter(max_events=600, window_seconds=600)
_EVERYBODY = 'all'

_PICTURE_SIZES = {'small': PREVIEW_SIZES['thumb'], 'large': PREVIEW_SIZES['medium']}
# Kept by the browser of the visitor only, and not for long: a picture can be withdrawn
_PICTURE_CACHE = 'private, max-age=600'

_THEMES = frozenset({'light', 'dark'})

_MOON_PHASE_KEYS = {
    'New Moon': 'moon.new_moon',
    'Waxing Crescent': 'moon.waxing_crescent',
    'First Quarter': 'moon.first_quarter',
    'Waxing Gibbous': 'moon.waxing_gibbous',
    'Full Moon': 'moon.full_moon',
    'Waning Gibbous': 'moon.waning_gibbous',
    'Last Quarter': 'moon.last_quarter',
    'Waning Crescent': 'moon.waning_crescent',
}
# Catalogues whose name on screen is not their identifier (the others are shown as they are)
_CATALOGUE_KEYS = {
    name: f'astrodex.collection_cat_{name.lower()}'
    for name in (
        'Bodies',
        'CommonName',
        'OpenNGC',
        'OpenIC',
        'Herschel400',
        'Pensack500',
        'GaryImm',
        'AbellPNe',
        'AbellClusters',
    )
}
# The filters of the gallery: icon, then the keys of their name, of the choice that filters nothing,
# and the start of the keys of the other choices
_FILTERS = {
    'kind': ('bi-stars', 'skytonight.table_type', 'skytonight.search_all_types', 'progress.class_'),
    'constellation': (
        'bi-geo-alt',
        'skytonight.table_constellation',
        'skytonight.search_all_constellations',
        'constellations.',
    ),
}
_BADGES_WITH_OWN_TEXT = frozenset({'first_class', 'dark_site', 'new_moon_night'})


# ---------------------------------------------------------------------------
# What every answer goes through
# ---------------------------------------------------------------------------


def clear_limits() -> None:
    """Forget who asked for what (tests)."""
    for counter in (_requests, _previews, _all_previews):
        counter.clear()


def _busy(seconds: int) -> Response:
    response = Response('Too many requests', status=429, mimetype='text/plain')
    response.headers['Retry-After'] = str(seconds)
    return response


@public_page_bp.before_request
def limit_requests() -> Response | None:
    client = client_network(request.remote_addr)
    if _requests.exceeded(client):
        return _busy(_requests.retry_after(client))
    _requests.record(client)
    return None


@public_page_bp.after_request
def keep_out_of_search_engines(response: Response) -> Response:
    """Nothing is indexed unless the page says so itself (``show_page``)."""
    response.headers.setdefault('X-Robots-Tag', 'noindex, nofollow')
    response.headers.setdefault('Cache-Control', 'no-store')
    return response


def _asked_language() -> str:
    """The language the visitor chose on the page, '' when it follows their browser."""
    asked = request.args.get('lang', '')
    return asked if asked in SUPPORTED_LANGUAGES else ''


def _language() -> str:
    asked = _asked_language()
    if asked:
        return asked
    return request.accept_languages.best_match(SUPPORTED_LANGUAGES, DEFAULT_LANGUAGE) or DEFAULT_LANGUAGE


def _render(template: str, status: int = 200, **content: Any) -> Response:
    language = _language()
    html = render_template(
        template,
        t=I18nManager(language).t,
        lang=language,
        version=get_repo_version(),
        languages=_languages_view(language, **content.get('blocks', {}).get('gallery', {}).get('choice', {})),
        **content,
    )
    response = Response(html, status=status, mimetype='text/html')
    response.headers['Vary'] = 'Accept-Language'
    return response


def _no_page() -> Response:
    return _render('public_page_missing.html', 404)


def _no_picture() -> Response:
    return Response('Not found', status=404, mimetype='text/plain')


# ---------------------------------------------------------------------------
# Texts
# ---------------------------------------------------------------------------


def _duration(minutes: float) -> str:
    """ "45 min", "3 h 20" - the same in every language."""
    whole = round(minutes)
    if whole < 60:
        return f'{whole} min'
    return f'{whole // 60} h {whole % 60:02d}' if whole % 60 else f'{whole // 60} h'


def _day(day: str, t: Any) -> str:
    """A day written out: "12 November 2026"."""
    if not day:
        return ''
    value = date.fromisoformat(day)
    return t('public_page.day', day=value.day, month=t(f'public_page.months.{value.month}'), year=value.year)


def _catalogue_name(catalogue: str | None, t: Any) -> str:
    key = _CATALOGUE_KEYS.get(catalogue or '')
    return t(key) if key else catalogue or ''


def _badge_texts(badge: dict[str, Any], t: Any) -> dict[str, str]:
    """The name and description of a badge, as the Progress page words them (static/js/progress.js)."""
    rule = 'catalogue_complete' if badge['complete_catalogue'] else badge['rule']
    base = f'progress.badges.{badge["id"]}' if rule in _BADGES_WITH_OWN_TEXT else f'progress.rules.{rule}'
    values = {'count': badge['target'], 'catalogue': _catalogue_name(badge['catalogue'], t)}
    return {
        'icon': badge['icon'],
        'name': t(f'{base}.name', **values),
        'description': t(f'{base}.description', **values),
    }


def _conditions_view(evening: dict[str, Any], t: Any) -> dict[str, Any]:
    phase = _MOON_PHASE_KEYS.get(evening['moon_phase'])
    return {
        'score': evening['score'],
        'level': evening['level'],
        'summary': t(f'week_outlook.verdict.{evening["verdict"]}')
        if evening['verdict']
        else t('public_page.conditions_unknown'),
        'moon': t(phase) if phase else t('week_outlook.moon'),
        'illumination': evening['moon_illumination'],
    }


def _query(**values: str | int) -> str:
    """The end of an address, with only what differs from the page as it opens."""
    kept = {name: value for name, value in values.items() if value}
    return f'?{urlencode(kept)}' if kept else ''


def _picture_view(picture: PublicPicture, t: Any) -> dict[str, str]:
    return {
        'id': picture.public_id,
        'name': picture.object_name,
        'type': t(picture.type_key) if picture.type_key else '',
        'constellation': t(f'constellations.{picture.constellation}') if picture.constellation else '',
        'day': picture.day,
        'day_text': _day(picture.day, t),
        'integration': _duration(picture.minutes) if picture.minutes else '',
    }


def _gallery_view(pictures: tuple[PublicPicture, ...], t: Any) -> dict[str, Any]:
    """The part of the gallery that was asked for, and the links to the others.

    The links are made from the choices ``public_gallery.view()`` understood, never from the address.
    """
    asked = request.args
    shown = public_gallery.view(
        pictures,
        kind=asked.get('kind', ''),
        constellation=asked.get('constellation', ''),
        sort=asked.get('sort', ''),
        page=asked.get('page', 1, type=int),
    )
    choice = {
        'kind': shown.kind,
        'constellation': shown.constellation,
        'sort': '' if shown.sort == public_gallery.NEWEST else shown.sort,
    }

    def link(**changes: str | int) -> str:
        return _query(**{**choice, **changes, 'lang': _asked_language()})

    def option(name: str, value: str, label: str, count: int | None = None) -> dict[str, Any]:
        return {'label': label, 'count': count, 'link': link(**{name: value}), 'current': value == choice[name]}

    def filter_menu(name: str, counts: dict[str, int]) -> dict[str, Any]:
        icon, title, everything, label = _FILTERS[name]
        chosen = choice[name]
        return {
            'icon': icon,
            'label': t(f'{label}{chosen}') if chosen else t(title),
            'active': bool(chosen),
            'options': [
                option(name, '', t(everything)),
                *(option(name, value, t(f'{label}{value}'), count) for value, count in counts.items()),
            ],
        }

    sorts = {sort: t(f'public_page.sort_{sort}') for sort in shown.sorts}
    constellations = sorted(shown.constellations.items(), key=lambda entry: text_key(t(f'constellations.{entry[0]}')))
    filters = [filter_menu('kind', shown.kinds), filter_menu('constellation', dict(constellations))]
    sort_menu = {
        'icon': 'bi-sort-down',
        'label': sorts[shown.sort],
        'active': False,
        'options': [
            option('sort', '' if sort == public_gallery.NEWEST else sort, label) for sort, label in sorts.items()
        ],
    }
    # A filter with a single choice sorts nothing out, nor does an order for a single picture
    menus = [menu for menu in filters if menu['active'] or len(menu['options']) > 2]
    if shown.total > 1:
        menus.append(sort_menu)
    return {
        'pictures': [_picture_view(picture, t) for picture in shown.pictures],
        'found': shown.found,
        'menus': menus,
        'everything': link(kind='', constellation=''),
        'page': shown.page,
        'pages': shown.pages,
        'previous': link(page=shown.page - 1 if shown.page > 2 else 0) if shown.page > 1 else None,
        'next': link(page=shown.page + 1) if shown.page < shown.pages else None,
        'choice': {**choice, 'page': shown.page if shown.page > 1 else 0},
    }


def _languages_view(language: str, **choice: str | int) -> list[dict[str, Any]]:
    """The languages of the page, each with the link that shows the same thing in that language."""
    return [
        {'code': code, 'name': name, 'link': _query(**choice, lang=code), 'current': code == language}
        for code, name in LANGUAGE_NAMES.items()
    ]


def _figures_view(stats: dict[str, Any], t: Any) -> list[dict[str, Any]]:
    """The figures, the one that says most first.

    Those that are zero are left out: nights only count what is in the Observation Log.
    """
    integration = stats['integration_minutes']
    figures = [
        ('bi-hourglass-split', _duration(integration) if integration else '', 'public_page.stats_integration'),
        ('bi-stars', stats['objects'], 'public_page.stats_objects'),
        ('bi-moon-stars', stats['nights'], 'public_page.stats_nights'),
        ('bi-compass', stats['constellations'], 'public_page.stats_constellations'),
    ]
    return [{'icon': icon, 'value': value, 'label': t(label)} for icon, value, label in figures if value]


def _blocks_view(blocks: dict[str, Any], t: Any) -> dict[str, Any]:
    """The blocks as the template shows them: texts and numbers, nothing else."""
    view: dict[str, Any] = {}
    if 'gallery' in blocks:
        view['gallery'] = _gallery_view(blocks['gallery'], t)
    if 'stats' in blocks:
        stats = blocks['stats']
        view['stats'] = {
            'figures': _figures_view(stats, t),
            'catalogues': [
                {**row, 'name': _catalogue_name(row['catalogue'], t)} for row in stats['catalogues'] if row['total']
            ],
        }
    if 'badges' in blocks:
        view['badges'] = [_badge_texts(badge, t) for badge in blocks['badges']]
    if 'equipment' in blocks:
        view['equipment'] = blocks['equipment']
    if 'conditions' in blocks:
        view['conditions'] = _conditions_view(blocks['conditions'], t)
    return view


# ---------------------------------------------------------------------------
# Pages
# ---------------------------------------------------------------------------


@public_page_bp.route('/<slug>', methods=['GET'])
def show_page(slug: str):
    """The public page of a member (``?lang=``, and ``kind``, ``constellation``, ``sort``, ``page`` for the gallery)."""
    page = public_page.find_page(slug)
    if page is None:
        return _no_page()
    config = load_config()
    t = I18nManager(_language()).t
    blocks = _blocks_view(public_page.build_blocks(page, config, _location_bortle()), t)
    # Both the admin and the member must want it
    indexable = page.settings['indexable'] and app_settings.get_app_settings().get('search_engine_indexing') is True
    response = _render(
        'public_page.html',
        slug=page.slug,
        title=page.title,
        about=page.settings['about'],
        blocks=blocks,
        indexable=indexable,
        address=external_base_url(),
    )
    if indexable:
        response.headers['X-Robots-Tag'] = 'index, nofollow'
    return response


@public_page_bp.route('/<slug>/sky', methods=['GET'])
def show_sky(slug: str):
    """Tonight's sky in a small frame, for another web site (``?theme=light|dark``, ``?lang=``)."""
    page = public_page.find_page(slug)
    evening = public_page.conditions(page, load_config()) if page else None
    if page is None or evening is None:
        return _no_page()
    theme = request.args.get('theme', '')
    return _render(
        'public_sky.html',
        slug=page.slug,
        title=page.title,
        conditions=_conditions_view(evening, I18nManager(_language()).t),
        theme=theme if theme in _THEMES else '',
    )


# ---------------------------------------------------------------------------
# Pictures
# ---------------------------------------------------------------------------


@public_page_bp.route('/<slug>/photos/<public_id>/<size>', methods=['GET'])
def show_picture(slug: str, public_id: str, size: str):
    """A picture of the gallery, at one of two reduced sizes."""
    max_side = _PICTURE_SIZES.get(size)
    page = public_page.find_page(slug)
    if max_side is None or page is None:
        return _no_picture()
    picture = public_page.find_picture(page, load_config(), public_id)
    if picture is None:
        return _no_picture()
    data = ready_thumbnail(picture.path, max_side)
    if data is None:
        client = client_network(request.remote_addr)
        for counter, key in ((_previews, client), (_all_previews, _EVERYBODY)):
            if counter.exceeded(key):
                return _busy(counter.retry_after(key))
        _previews.record(client)
        _all_previews.record(_EVERYBODY)
        data = thumbnail_bytes(picture.path, max_side)
    if data is None:
        # Never the file itself: it still carries what the camera wrote in it
        return _no_picture()
    response = Response(data, mimetype=THUMBNAIL_MIMETYPE)
    response.headers['Cache-Control'] = _PICTURE_CACHE
    return response
