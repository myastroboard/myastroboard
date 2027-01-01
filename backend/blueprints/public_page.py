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

from flask import Blueprint, Response, render_template, request

from blueprints.progress import _location_bortle
from community import public_page
from connectors import allsky_snapshot
from observation import astrodex
from utils import app_settings
from utils.i18n_utils import DEFAULT_LANGUAGE, SUPPORTED_LANGUAGES, I18nManager
from utils.image_thumbnails import PREVIEW_SIZES, THUMBNAIL_MIMETYPE, ready_thumbnail, thumbnail_bytes
from utils.ingress import external_base_url
from utils.logging_config import get_logger
from utils.rate_limit import SlidingWindowCounter, client_network
from utils.repo_config import load_config
from utils.txtconf_loader import get_repo_version

logger = get_logger(__name__)

public_page_bp = Blueprint('public_page', __name__, url_prefix='/u')

# A page with all its pictures is about 70 requests. Visitors behind a proxy that is not declared
# in the settings count as one, so the limit is well above what one of them needs.
_requests = SlidingWindowCounter(max_events=600, window_seconds=60)
# Making a preview decodes a whole photograph. Made once, it is kept in memory: only a first visit,
# or somebody trying to keep the server busy, asks for many.
_previews = SlidingWindowCounter(max_events=150, window_seconds=600)
_all_previews = SlidingWindowCounter(max_events=600, window_seconds=600)
_EVERYBODY = 'all'

_PICTURE_SIZES = {'small': PREVIEW_SIZES['thumb'], 'large': PREVIEW_SIZES['medium']}
# Kept by the browser of the visitor only, and not for long: a picture can be withdrawn
_PICTURE_CACHE = 'private, max-age=600'
_ALLSKY_CACHE = 'private, max-age=60'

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


def _language() -> str:
    asked = request.args.get('lang', '')
    if asked in SUPPORTED_LANGUAGES:
        return asked
    return request.accept_languages.best_match(SUPPORTED_LANGUAGES, DEFAULT_LANGUAGE) or DEFAULT_LANGUAGE


def _render(template: str, status: int = 200, **content: Any) -> Response:
    language = _language()
    html = render_template(template, t=I18nManager(language).t, lang=language, version=get_repo_version(), **content)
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


def _blocks_view(blocks: dict[str, Any], t: Any) -> dict[str, Any]:
    """The blocks as the template shows them: texts and numbers, nothing else."""
    view: dict[str, Any] = {}
    if 'gallery' in blocks:
        view['gallery'] = [
            {
                'id': picture.public_id,
                'name': picture.object_name,
                'day': picture.day,
                'day_text': _day(picture.day, t),
                'integration': _duration(picture.minutes) if picture.minutes else '',
            }
            for picture in blocks['gallery']
        ]
    if 'stats' in blocks:
        stats = blocks['stats']
        view['stats'] = {
            # Figures that are zero are left out: nights only count what is in the Observation Log
            'integration': _duration(stats['integration_minutes']) if stats['integration_minutes'] else '',
            'objects': stats['objects'],
            'nights': stats['nights'],
            'constellations': stats['constellations'],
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
    view['allsky'] = 'allsky' in blocks
    return view


# ---------------------------------------------------------------------------
# Pages
# ---------------------------------------------------------------------------


@public_page_bp.route('/<slug>', methods=['GET'])
def show_page(slug: str):
    """The public page of a member."""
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
    if max_side is None or page is None or not astrodex.is_public_id(public_id):
        return _no_picture()
    shown = public_page.gallery(page, load_config())
    picture = next((picture for picture in shown if picture.public_id == public_id), None)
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


@public_page_bp.route('/<slug>/allsky', methods=['GET'])
def show_allsky(slug: str):
    """The live picture of the AllSky camera, a minute old at most."""
    page = public_page.find_page(slug)
    camera = public_page.allsky_camera(load_config()) if page and page.shows('allsky') else None
    data = allsky_snapshot.latest(camera) if camera else None
    if data is None:
        return _no_picture()
    response = Response(data, mimetype=allsky_snapshot.MIMETYPE)
    response.headers['Cache-Control'] = _ALLSKY_CACHE
    return response
