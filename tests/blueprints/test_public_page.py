"""The public pages over HTTP, seen by somebody without an account.

Most of these tests are about what must not happen: a page that shows itself unasked, an answer that
gives the member, the account or the position of the site away, a picture handed over as it was sent.
"""

import io
import json
import re
from datetime import UTC, datetime, timedelta
from html import unescape
from pathlib import Path
from urllib.parse import quote

import pytest
from PIL import Image
from PIL.ExifTags import GPS, IFD, Base

from app import app
from blueprints import public_page as visitor_routes
from cache import cache_store
from community import public_gallery, public_page
from observation import astrodex, observation_sessions
from tests.session_helpers import fill_session
from utils import app_settings, image_thumbnails, repo_config
from utils.auth import user_manager
from utils.i18n_utils import SUPPORTED_LANGUAGES

SLUG = 'night-garden'
LOGIN = 'zorglub-login'
SITE = {
    'id': 'site-1234',
    'name': 'Secretville',
    'latitude': 43.123456,
    'longitude': 5.654321,
    'elevation': 612,
    'timezone': 'Pacific/Chatham',
    'bortle': 3,
}
# Everything a visitor must never be able to read, wherever it could come from
SECRETS = (
    LOGIN,
    'Members Only Name',
    'bio for the members',
    'Secretville',
    'site-1234',
    '43.12',
    '5.65',
    '612',
    'Chatham',
    'picture-note',
    'item-note',
    'log-note',
    'Hidden Galaxy',
    'PrivateCam',
)


def _jpeg(size=(1600, 1200)):
    """A photograph with a GPS position and a camera serial number in its EXIF block."""
    exif = Image.Exif()
    exif[Base.Make] = 'PrivateCam'
    exif[Base.BodySerialNumber] = 'SERIAL-42'
    exif.get_ifd(IFD.GPSInfo)[GPS.GPSLatitude] = (43.0, 7.0, 24.0)
    buffer = io.BytesIO()
    Image.new('RGB', size, (20, 40, 90)).save(buffer, format='JPEG', exif=exif)
    return buffer.getvalue()


@pytest.fixture(autouse=True)
def public_env(monkeypatch, tmp_path):
    """Public pages allowed by the admin, one site, and nothing remembered from another test."""
    monkeypatch.setattr(astrodex, 'ASTRODEX_IMAGES_DIR', str(tmp_path / 'images'))
    (tmp_path / 'images').mkdir()
    monkeypatch.setattr(public_page.achievements, 'catalogue_totals', lambda: {'Messier': 110})
    config = repo_config.load_config()
    config['locations'] = [dict(SITE, is_install_default=True)]
    repo_config.save_config(config)
    app_settings.save_app_settings({**app_settings.get_app_settings(), 'public_pages_enabled': True})
    for clear in (
        public_page.clear_caches,
        visitor_routes.clear_limits,
        image_thumbnails.clear_cache,
    ):
        clear()
    app.config['TESTING'] = True
    yield
    public_page.clear_caches()
    visitor_routes.clear_limits()


@pytest.fixture
def visitor():
    return app.test_client()


def _settings(**changes):
    app_settings.save_app_settings({**app_settings.get_app_settings(), **changes})


@pytest.fixture
def member(tmp_path):
    """A member with an open page, a picture on it, one they excluded, and a log."""
    user_manager.create_user(LOGIN, 'password-123', 'user')
    user = user_manager.get_user_by_username(LOGIN)
    user_id = user.user_id
    user_manager.update_user_profile(user_id, {'display_name': 'Members Only Name', 'bio': 'bio for the members'})
    user_manager.update_public_page(user_id, {'enabled': True, 'slug': SLUG, 'title': 'Night garden'})
    for name in ('Orion Nebula', 'Hidden Galaxy'):
        item = astrodex.create_astrodex_item(
            user_id, {'name': name, 'type': 'Emission Nebula', 'constellation': 'Orion', 'notes': 'item-note'}
        )
        filename = f'{user_id}_{"a" * 8}-{"b" * 4}-{"c" * 4}-{"d" * 4}-{abs(hash(name)) % 10**12:012d}.jpg'
        (tmp_path / 'images' / filename).write_bytes(_jpeg())
        picture = astrodex.add_picture_to_item(
            user_id,
            item['id'],
            {
                'filename': filename,
                'date': '2026-11-12T22:41',
                'integration_minutes': 200,
                'notes': 'picture-note',
                'location_id': SITE['id'],
                'location_name': SITE['name'],
                'latitude': SITE['latitude'],
                'longitude': SITE['longitude'],
                'elevation': SITE['elevation'],
                'public_excluded': name == 'Hidden Galaxy',
            },
        )
        assert picture
    observation_sessions.create_session(
        user_id, LOGIN, {'date': '2026-11-12', 'location_id': SITE['id'], 'notes': 'log-note'}
    )
    return user


def _show(user, **changes):
    user_manager.update_public_page(user.user_id, changes)


def _public_id(user):
    (picture,) = public_page.gallery(public_page.find_page(SLUG), {})
    return picture.public_id


def _exclude(user, excluded=True, name='Orion Nebula'):
    item, picture = _picture(user, name)
    assert astrodex.update_picture(user.user_id, item['id'], picture['id'], {'public_excluded': excluded})


def _add(user, name, count=1, **item):
    """More pictures on the page, all from the same file."""
    added = astrodex.create_astrodex_item(user.user_id, {'name': name, **item})
    _item, source = _picture(user)
    for _ in range(count):
        astrodex.add_picture_to_item(
            user.user_id, added['id'], {'filename': source['filename'], 'date': '2026-10-01', 'integration_minutes': 30}
        )


def _names(html):
    """The names of the pictures of the gallery, in the order of the page."""
    return re.findall(r'loading="lazy">\s*<strong>(.*?)</strong>\s*(?:<span|</a>)', html)


def _picture(user, name='Orion Nebula'):
    for item in astrodex.load_user_astrodex(user.user_id)['items']:
        if item['name'] == name:
            return item, item['pictures'][0]
    raise LookupError(name)


def _store_evening(now=None, **night):
    """What the scheduler keeps for the site: a week outlook and a Moon report."""
    now = now or datetime.now(UTC)
    nights = []
    for offset in range(3):
        start = now + timedelta(days=offset, hours=1)
        nights.append(
            {
                'date': start.date().isoformat(),
                'start': start.isoformat(),
                'end': (start + timedelta(hours=9)).isoformat(),
                'dark_hours': 9.0,
                'moonless_hours': 4.0,
                'moon_illumination_percent': 37,
                'available': True,
                'score': 7.3,
                'verdict': 'clear',
                'wind_kmh': 12.5,
                **night,
            }
        )
    cache_store.update_location_cache(
        'week_outlook', SITE['id'], {'timezone': SITE['timezone'], 'generated_at': now.isoformat(), 'nights': nights}
    )
    cache_store.update_location_cache(
        'moon_report',
        SITE['id'],
        {'location': SITE, 'moon': {'phase_name': 'First Quarter', 'next_moonrise': '2026-11-13 14:07'}},
    )


class TestNothingUnasked:
    """Two switches, both off by default: one that is off is enough. Then the pictures that are excluded."""

    def test_off_for_a_new_install_and_a_new_account(self):
        assert app_settings._DEFAULTS['public_pages_enabled'] is False
        user_manager.create_user('fresh', 'password-123', 'user')
        page = user_manager.get_user_by_username('fresh').profile['public_page']
        assert page['enabled'] is False
        assert page['indexable'] is False

    def test_an_excluded_picture_is_nowhere_on_the_page(self, member, visitor):
        """Neither in the gallery nor in what the filters offer and count."""
        html = visitor.get(f'/u/{SLUG}').get_data(as_text=True)
        assert _names(html) == ['Orion Nebula']
        assert 'Hidden Galaxy' not in html

    def test_any_mark_on_a_picture_excludes_it(self, member, visitor):
        """A record written by hand or restored: of the two mistakes, the one that shows nothing."""
        collection = astrodex.load_user_astrodex(member.user_id)
        for item in collection['items']:
            item['pictures'][0]['public_excluded'] = 'false'
        astrodex.save_user_astrodex(member.user_id, collection)
        assert _names(visitor.get(f'/u/{SLUG}').get_data(as_text=True)) == []

    def test_only_the_gallery_is_on_once_open(self, member, visitor):
        _store_evening()
        html = visitor.get(f'/u/{SLUG}').get_data(as_text=True)
        assert 'Orion Nebula' in html
        for block in ('pp-stats', 'pp-badges', 'pp-equipment', 'pp-conditions'):
            assert block not in html

    @pytest.mark.parametrize(
        'close',
        [
            lambda user: _settings(public_pages_enabled=False),
            lambda user: _show(user, enabled=False),
            lambda user: user_manager.reset_user_profile(user.user_id),
            lambda user: user_manager.update_user(user.user_id, role='read-only'),
            lambda user: user_manager.delete_user(user.user_id),
        ],
        ids=['admin', 'member', 'moderation', 'read-only account', 'deleted account'],
    )
    def test_a_page_that_is_not_shown_looks_like_one_that_never_existed(self, member, visitor, close):
        _store_evening()
        _show(member, show_conditions=True, location_id=SITE['id'])
        public_id = _public_id(member)
        paths = ('', '/sky', f'/photos/{public_id}/small')
        assert visitor.get(f'/u/{SLUG}').status_code == 200
        close(member)
        for path in paths:
            closed, unknown = visitor.get(f'/u/{SLUG}{path}'), visitor.get(f'/u/nobody-here{path}')
            assert closed.status_code == unknown.status_code == 404
            assert closed.data == unknown.data
            assert dict(closed.headers) == dict(unknown.headers)

    def test_a_value_that_is_not_true_does_not_open_anything(self, member, visitor):
        """Settings written by hand or by a restored backup."""
        _settings(public_pages_enabled='false')
        assert visitor.get(f'/u/{SLUG}').status_code == 404


class TestNothingGivenAway:
    @pytest.fixture
    def everything(self, member, monkeypatch):
        """A page with every block on."""
        from community import members

        monkeypatch.setattr(
            members,
            'equipment_block',
            lambda _user_id: [{'name': 'Wide field', 'telescope': 'Redcat 51', 'camera': None}],
        )
        _store_evening()
        config = repo_config.load_config()
        config.setdefault('connectors', {})['allsky'] = {'enabled': True, 'url': 'http://192.168.1.77/allsky'}
        repo_config.save_config(config)
        _show(
            member,
            about='Hello from the garden',
            location_id=SITE['id'],
            show_stats=True,
            show_badges=True,
            show_equipment=True,
            show_conditions=True,
        )
        return member

    def test_no_answer_carries_a_secret(self, everything, visitor):
        """Every public answer, body and headers, against everything that must stay inside."""
        secrets = (*SECRETS, everything.user_id, '192.168.1.77', 'allsky', '.jpg', 'moonrise', '14:07', '22:41', '12.5')
        answers = [visitor.get(f'/u/{SLUG}?lang={language}') for language in SUPPORTED_LANGUAGES]
        answers += [visitor.get(f'/u/{SLUG}/sky'), visitor.get('/u/nobody-here'), visitor.get('/robots.txt')]
        html = answers[0].get_data(as_text=True)
        assert 'Redcat 51' in html and 'pp-conditions' in html
        for answer in answers:
            text = answer.get_data(as_text=True) + json.dumps(dict(answer.headers))
            assert [secret for secret in secrets if secret in text] == []

    def test_the_title_never_falls_back_on_a_name_of_the_instance(self, everything, visitor):
        _show(everything, title='')
        html = visitor.get(f'/u/{SLUG}').get_data(as_text=True)
        assert f'<h1>{SLUG}</h1>' in html

    def test_the_evening_has_no_time_and_no_date(self, everything, visitor):
        """The time at which a site gets dark, day after day, gives its position away."""
        for path in (f'/u/{SLUG}', f'/u/{SLUG}/sky'):
            html = visitor.get(path).get_data(as_text=True)
            block = re.search(r'<div class="pp-conditions">.*?</div>\s*</div>', html, re.DOTALL).group(0)
            assert '7</strong>' in block
            assert not re.search(r'\d{1,2}:\d{2}|20\d\d-|\d+\.\d', block)

    def test_the_member_sees_no_more_than_a_stranger(self, everything, visitor):
        with app.test_client() as signed_in:
            with signed_in.session_transaction() as session:
                fill_session(session, everything)
            for path in ('', '/sky', f'/photos/{_public_id(everything)}/small'):
                mine, theirs = signed_in.get(f'/u/{SLUG}{path}'), visitor.get(f'/u/{SLUG}{path}')
                assert mine.data == theirs.data
                assert 'Set-Cookie' not in mine.headers
                assert 'Set-Cookie' not in theirs.headers
                assert 'Cookie' not in mine.headers.get('Vary', '')

    def test_a_site_taken_from_the_member_is_no_longer_shown(self, everything, visitor):
        config = repo_config.load_config()
        config['locations'] = [dict(SITE, id='another-site', is_install_default=True)]
        repo_config.save_config(config)
        assert 'pp-conditions' not in visitor.get(f'/u/{SLUG}').get_data(as_text=True)
        assert visitor.get(f'/u/{SLUG}/sky').status_code == 404

    def test_the_other_members_do_not_learn_what_is_excluded(self, member):
        user_manager.create_user('curious', 'password-123', 'user')
        curious = user_manager.get_user_by_username('curious')
        seen = astrodex.get_visible_astrodex(curious.user_id, 'curious', private_mode=False)
        assert any(item['name'] == 'Orion Nebula' for item in seen['items'])
        assert astrodex.PUBLIC_EXCLUDED_FIELD not in json.dumps(seen)


class TestText:
    def test_what_the_member_writes_is_text(self, member, visitor):
        """Title, text, object name: shown as typed, never read as markup."""
        attack = '"><script>alert(1)</script><img src=x onerror=alert(1)>'
        _show(member, title=attack[:60], about=attack + '\nsecond line')
        html = visitor.get(f'/u/{SLUG}').get_data(as_text=True)
        assert '<script' not in html
        assert '<img src=x' not in html
        assert '&lt;script&gt;' in html

    def test_an_object_name_is_text(self, member, visitor):
        markup = '<svg onload=alert(1)>'
        _add(member, markup, type=markup, constellation=markup)
        html = visitor.get(f'/u/{SLUG}').get_data(as_text=True)
        assert '<svg' not in html
        assert '&lt;svg onload' in html

    def test_nothing_of_the_address_is_repeated(self, member, visitor):
        """Filters, order, page and language: a value that is not one of the page's own is dropped."""
        _add(member, 'M 31', 30)
        odd = quote('evil"><b>')
        query = '&'.join(f'{name}={odd}' for name in ('lang', 'kind', 'constellation', 'sort', 'page', 'evil'))
        html = visitor.get(f'/u/{SLUG}?{query}').get_data(as_text=True)
        assert 'evil' not in html
        assert len(_names(html)) == public_gallery.PAGE_SIZE

    def test_no_script_and_no_inline_style(self, member, visitor):
        """The policy refuses both, so a page that used them would be broken."""
        for path in (f'/u/{SLUG}', '/u/nobody-here'):
            html = visitor.get(path).get_data(as_text=True)
            assert not re.search(r'<script|\sstyle=|\son[a-z]+=|javascript:', html)

    def test_an_unknown_language_or_theme_is_not_repeated(self, member, visitor):
        _store_evening()
        _show(member, show_conditions=True, location_id=SITE['id'])
        html = visitor.get(f'/u/{SLUG}/sky?theme=evil"x&lang=evil"x').get_data(as_text=True)
        assert 'evil' not in html
        assert '<html lang="en">' in html

    @pytest.mark.parametrize('language', SUPPORTED_LANGUAGES)
    def test_every_text_exists_in_every_language(self, member, visitor, language):
        _store_evening()
        _show(member, show_conditions=True, location_id=SITE['id'], show_stats=True, show_badges=True)
        html = visitor.get(f'/u/{SLUG}', headers={'Accept-Language': language}).get_data(as_text=True)
        assert f'<html lang="{language}">' in html
        texts = re.sub(r'(href|src|srcset)="[^"]*"', '', html)
        assert not re.search(r'\b(public_page|week_outlook|moon|progress|auth|privacy_notice)\.[a-z]', texts)
        assert '{' not in texts

    def test_a_figure_that_is_zero_is_left_out(self, member, visitor, monkeypatch):
        """Nights only count what is in the log: "0 nights" next to 30 hours of integration reads wrong."""
        stats = {'objects': 8, 'integration_minutes': 1796, 'nights': 0, 'constellations': 6, 'catalogues': []}
        monkeypatch.setattr(public_page, 'build_blocks', lambda *_args: {'stats': stats})
        html = visitor.get(f'/u/{SLUG}').get_data(as_text=True)
        assert '29 h 56' in html
        assert 'Constellations' in html
        assert 'Nights of imaging' not in html


class TestGallery:
    """Filters, order and pages: plain links, since the page has no script."""

    def _links(self, html, part):
        """What each link of a menu of the gallery leads to, by its text."""
        found = re.findall(r'<a href="([^"]*)#gallery"[^>]*><span>([^<]*)</span>', html)
        links = {unescape(text): unescape(address) for address, text in found}
        return {text: address for text, address in links.items() if part in address}

    def test_each_link_gives_what_it_says(self, member, visitor):
        _add(member, 'M 31', type='Galaxy', constellation='Andromeda')
        _add(member, 'M 33', type='Galaxy', constellation='Triangulum')
        html = visitor.get(f'/u/{SLUG}').get_data(as_text=True)
        galaxies = self._links(html, 'kind=')['Galaxies']
        html = visitor.get(galaxies).get_data(as_text=True)
        assert sorted(_names(html)) == ['M 31', 'M 33']
        andromeda = self._links(html, 'constellation=')['Andromeda']
        assert 'kind=galaxy' in andromeda
        assert _names(visitor.get(andromeda).get_data(as_text=True)) == ['M 31']
        by_name = self._links(html, 'sort=')['By name']
        assert _names(visitor.get(by_name).get_data(as_text=True)) == ['M 31', 'M 33']

    def test_a_card_says_what_the_object_is(self, member, visitor):
        card = visitor.get(f'/u/{SLUG}?lang=fr').get_data(as_text=True).split('id="thumb-')[1].split('</li>')[0]
        assert [
            text for text in ('Nébuleuse à émission', 'Orion', '12 novembre 2026', '3 h 20') if text not in card
        ] == []

    def test_the_rating_serves_to_sort_and_is_not_shown(self, member, visitor):
        item, picture = _picture(member)
        astrodex.update_picture(member.user_id, item['id'], picture['id'], {'rating': 4.5})
        _add(member, 'M 31')
        html = visitor.get(f'/u/{SLUG}?sort=best').get_data(as_text=True)
        assert _names(html) == ['Orion Nebula', 'M 31']
        assert '4.5' not in html

    def test_pages_follow_each_other(self, member, visitor):
        _add(member, 'M 31', 30)
        address, seen = f'/u/{SLUG}?sort=name&lang=es', []
        while address:
            html = visitor.get(address).get_data(as_text=True)
            seen += _names(html)
            assert '<html lang="es">' in html
            following = re.search(r'href="([^"]*)#gallery" rel="next"', html)
            address = unescape(following.group(1)) if following else None
        assert seen == ['M 31'] * 30 + ['Orion Nebula']

    def test_the_pictures_of_a_page_open_one_after_the_other(self, member, visitor):
        """Each picture of the page has its large view, and no other picture has one."""
        _add(member, 'M 31', 30)
        html = visitor.get(f'/u/{SLUG}?page=2').get_data(as_text=True)
        thumbs, views = re.findall(r'id="thumb-(\w+)"', html), re.findall(r'id="photo-(\w+)"', html)
        assert thumbs == views and len(views) == 31 - public_gallery.PAGE_SIZE
        assert set(re.findall(r'href="#photo-(\w+)"', html)) == set(views)

    def test_filters_without_any_picture_in_common(self, member, visitor):
        _add(member, 'M 31', type='Galaxy', constellation='Andromeda')
        html = visitor.get(f'/u/{SLUG}?kind=galaxy&constellation=orion&lang=fr').get_data(as_text=True)
        assert _names(html) == []
        assert 'Aucune photo ne correspond' in html
        assert f'href="/u/{SLUG}?lang=fr#gallery"' in html

    def test_a_single_picture_needs_no_filter(self, member, visitor):
        assert 'pp-toolbar' not in visitor.get(f'/u/{SLUG}').get_data(as_text=True)


class TestLanguage:
    def test_the_visitor_can_choose(self, member, visitor):
        """Whatever the browser asks for, and without losing the filters."""
        _add(member, 'M 31', type='Galaxy')
        html = visitor.get(f'/u/{SLUG}?kind=galaxy&sort=name', headers={'Accept-Language': 'de'}).get_data(as_text=True)
        assert '<html lang="de">' in html
        links = {
            code: unescape(link) for link, code in re.findall(r'<a href="(\?[^"]*)" lang="(..)" hreflang="\2"', html)
        }
        assert set(links) == set(SUPPORTED_LANGUAGES)
        html = visitor.get(f'/u/{SLUG}{links["it"]}', headers={'Accept-Language': 'de'}).get_data(as_text=True)
        assert '<html lang="it">' in html
        assert _names(html) == ['M 31']
        # The choice follows every other link of the page: there is no cookie to remember it
        gallery_links = re.findall(r'href="([^"]*)#gallery"', html)
        assert gallery_links and all('lang=it' in link for link in gallery_links)

    def test_a_link_to_the_page_keeps_the_language_of_each_reader(self, member, visitor):
        """Nobody chose one: the links do not force the language of the first reader on the next."""
        _add(member, 'M 31')
        html = visitor.get(f'/u/{SLUG}', headers={'Accept-Language': 'fr'}).get_data(as_text=True)
        gallery_links = re.findall(r'href="([^"]*)#gallery"', html)
        assert gallery_links and not any('lang=' in link for link in gallery_links)

    def test_also_on_a_page_that_is_missing(self, visitor):
        html = visitor.get('/u/nobody-here?lang=pt').get_data(as_text=True)
        assert '<html lang="pt">' in html and 'hreflang="ca"' in html


class TestHeaders:
    def test_the_page_runs_nothing_and_cannot_be_framed(self, member, visitor):
        headers = visitor.get(f'/u/{SLUG}').headers
        policy = headers['Content-Security-Policy']
        assert "default-src 'none'" in policy
        assert "frame-ancestors 'none'" in policy
        assert "form-action 'none'" in policy
        assert 'unsafe' not in policy and 'script-src' not in policy
        assert headers['Referrer-Policy'] == 'no-referrer'
        assert headers['X-Content-Type-Options'] == 'nosniff'
        assert headers['Cache-Control'] == 'no-store'

    def test_only_the_widget_goes_in_another_site(self, member, visitor):
        _store_evening()
        _show(member, show_conditions=True, location_id=SITE['id'])
        response = visitor.get(f'/u/{SLUG}/sky?theme=dark')
        assert 'frame-ancestors *' in response.headers['Content-Security-Policy']
        assert "default-src 'none'" in response.headers['Content-Security-Policy']
        html = response.get_data(as_text=True)
        assert 'data-theme="dark"' in html
        assert '<form' not in html and '<button' not in html

    def test_a_picture_opened_alone_runs_nothing(self, member, visitor):
        headers = visitor.get(f'/u/{SLUG}/photos/{_public_id(member)}/large').headers
        assert 'sandbox' in headers['Content-Security-Policy']
        assert headers['Cache-Control'] == 'private, max-age=600'

    @pytest.mark.parametrize(
        'admin, owner, indexed', [(False, False, False), (False, True, False), (True, False, False), (True, True, True)]
    )
    def test_listed_by_search_engines_only_when_both_want_it(self, member, visitor, admin, owner, indexed):
        _settings(search_engine_indexing=admin)
        _show(member, indexable=owner)
        response = visitor.get(f'/u/{SLUG}')
        assert ('noindex' not in response.headers['X-Robots-Tag']) is indexed
        assert ('content="noindex' not in response.get_data(as_text=True)) is indexed
        picture = visitor.get(f'/u/{SLUG}/photos/{_public_id(member)}/small')
        assert 'noindex' in picture.headers['X-Robots-Tag']

    def test_robots_may_read_public_pages_only_when_there_are_some(self, visitor):
        assert 'Allow: /u/\n' in visitor.get('/robots.txt').get_data(as_text=True)
        _settings(public_pages_enabled=False)
        assert '/u/' not in visitor.get('/robots.txt').get_data(as_text=True)

    def test_a_shared_link_has_a_preview(self, member, visitor):
        _settings(external_base_url='https://sky.example.org/board')
        html = visitor.get(f'/u/{SLUG}').get_data(as_text=True)
        address = f'https://sky.example.org/board/u/{SLUG}'
        assert f'property="og:url" content="{address}"' in html
        assert f'<link href="{address}" rel="canonical">' in html
        assert f'property="og:image" content="{address}/photos/{_public_id(member)}/large"' in html

    def test_only_reading_is_possible(self, visitor):
        routes = [rule for rule in app.url_map.iter_rules() if rule.endpoint.startswith('public_page.')]
        assert len(routes) == 3
        assert all(rule.methods == {'GET', 'HEAD', 'OPTIONS'} for rule in routes)


class TestPictures:
    def test_a_picture_is_drawn_again_without_what_the_camera_wrote(self, member, visitor):
        for size, side in (('small', 400), ('large', 1080)):
            response = visitor.get(f'/u/{SLUG}/photos/{_public_id(member)}/{size}')
            assert response.mimetype == 'image/webp'
            assert b'PrivateCam' not in response.data and b'SERIAL-42' not in response.data
            assert b'EXIF' not in response.data and b'XMP' not in response.data
            with Image.open(io.BytesIO(response.data)) as image:
                assert max(image.size) == side
                assert not image.getexif()

    def test_the_original_is_never_given_even_when_it_cannot_be_reduced(self, member, visitor, monkeypatch):
        monkeypatch.setattr(visitor_routes, 'ready_thumbnail', lambda *_args: None)
        monkeypatch.setattr(visitor_routes, 'thumbnail_bytes', lambda *_args: None)
        response = visitor.get(f'/u/{SLUG}/photos/{_public_id(member)}/large')
        assert response.status_code == 404
        assert response.data == b'Not found'

    def test_a_picture_excluded_is_gone_at_once(self, member, visitor):
        """Even one already drawn and kept in memory."""
        address = f'/u/{SLUG}/photos/{_public_id(member)}/small'
        assert visitor.get(address).status_code == 200
        _exclude(member)
        assert visitor.get(address).status_code == 404
        assert 'Orion Nebula' not in visitor.get(f'/u/{SLUG}').get_data(as_text=True)
        _exclude(member, False)
        assert visitor.get(address).status_code == 200

    def test_the_private_mode_of_the_astrodex_wins(self, member, visitor):
        public_id = _public_id(member)
        config = repo_config.load_config()
        config.setdefault('astrodex', {})['private'] = True
        repo_config.save_config(config)
        assert visitor.get(f'/u/{SLUG}/photos/{public_id}/small').status_code == 404
        assert 'Orion Nebula' not in visitor.get(f'/u/{SLUG}').get_data(as_text=True)

    def test_a_gallery_that_is_off_gives_no_picture(self, member, visitor):
        public_id = _public_id(member)
        _show(member, show_gallery=False)
        assert visitor.get(f'/u/{SLUG}/photos/{public_id}/small').status_code == 404

    def test_a_picture_is_only_on_the_page_of_its_owner(self, member, visitor):
        user_manager.create_user('neighbour', 'password-123', 'user')
        neighbour = user_manager.get_user_by_username('neighbour')
        user_manager.update_public_page(neighbour.user_id, {'enabled': True, 'slug': 'next-door'})
        assert visitor.get(f'/u/next-door/photos/{_public_id(member)}/small').status_code == 404

    def test_an_excluded_picture_has_no_address(self, member, visitor):
        """Its own name neither, for whoever noted it while it was shown."""
        _exclude(member, False, 'Hidden Galaxy')
        page = public_page.find_page(SLUG)
        noted = next(
            picture.public_id for picture in public_page.gallery(page, {}) if picture.object_name == 'Hidden Galaxy'
        )
        _exclude(member, True, 'Hidden Galaxy')
        assert visitor.get(f'/u/{SLUG}/photos/{noted}/small').status_code == 404
        _item, hidden = _picture(member, 'Hidden Galaxy')
        for name in (hidden['id'], hidden['filename'], '0' * 16, '..%2f..%2fetc', ''):
            assert visitor.get(f'/u/{SLUG}/photos/{name}/small').status_code == 404
        assert visitor.get(f'/u/{SLUG}/photos/{_public_id(member)}/original').status_code == 404

    def test_a_record_naming_a_file_of_another_account_shows_nothing(self, member, visitor):
        """A restored or hand-edited record must not open somebody else's file."""
        user_manager.create_user('thief', 'password-123', 'user')
        thief = user_manager.get_user_by_username('thief')
        user_manager.update_public_page(thief.user_id, {'enabled': True, 'slug': 'thief-page'})
        _item, picture = _picture(member, 'Hidden Galaxy')
        item = astrodex.create_astrodex_item(thief.user_id, {'name': 'Mine'})
        collection = astrodex.load_user_astrodex(thief.user_id)
        collection['items'][0]['pictures'] = [
            {'id': 'p1', 'filename': picture['filename']},
            {'id': 'p2', 'filename': '../../myastroboard.db'},
        ]
        astrodex.save_user_astrodex(thief.user_id, collection)
        assert item
        assert public_page.gallery(public_page.find_page('thief-page'), {}) == ()


class TestCost:
    def test_too_many_requests_from_one_network(self, member, visitor, monkeypatch):
        monkeypatch.setattr(visitor_routes._requests, 'max_events', 3)
        statuses = [visitor.get(f'/u/{SLUG}').status_code for _ in range(4)]
        assert statuses == [200, 200, 200, 429]
        refused = visitor.get(f'/u/{SLUG}')
        assert int(refused.headers['Retry-After']) > 0
        other = visitor.get(f'/u/{SLUG}', environ_base={'REMOTE_ADDR': '198.51.100.7'})
        assert other.status_code == 200

    def test_no_address_ends_like_a_file(self, member, visitor):
        """A proxy told to cache files goes by the end of the address and ignores what the answer says."""
        html = visitor.get(f'/u/{SLUG}').get_data(as_text=True)
        addresses = re.findall(r'/u/[^" ]+', html)
        assert any('/photos/' in address for address in addresses)
        assert not [address for address in addresses if '.' in address]

    def test_making_previews_has_its_own_limit(self, member, visitor, monkeypatch):
        """A preview that is ready is still given: only the work is limited."""
        monkeypatch.setattr(visitor_routes._previews, 'max_events', 1)
        path = f'/u/{SLUG}/photos/{_public_id(member)}'
        assert visitor.get(f'{path}/small').status_code == 200
        assert visitor.get(f'{path}/large').status_code == 429
        assert visitor.get(f'{path}/small').status_code == 200

    def test_the_figures_are_not_computed_for_each_visitor(self, member, visitor, monkeypatch):
        calls = []
        load = public_page.members.load_member_data
        monkeypatch.setattr(public_page.members, 'load_member_data', lambda *args: calls.append(args) or load(*args))
        _show(member, show_stats=True)
        for _ in range(3):
            visitor.get(f'/u/{SLUG}')
        assert len(calls) == 1

    def test_a_page_says_nothing_in_the_log_of_who_came(self, member, visitor, monkeypatch):
        import app as app_module

        lines = []
        monkeypatch.setattr(app_module.logger, 'info', lambda text, *_args: lines.append(text))
        with app.test_client() as signed_in:
            with signed_in.session_transaction() as session:
                fill_session(session, member)
            signed_in.get(f'/u/{SLUG}')
        assert lines == []


class TestStyle:
    """The pages have their own style sheet, which takes its colours from the one of the application."""

    CSS = Path(__file__).parents[2] / 'static' / 'css'

    def _dark_colours(self):
        text = (self.CSS / 'public_page.css').read_text(encoding='utf-8')
        block = text.split('html:not([data-theme]) {')[1].split('}')[0]
        return dict(re.findall(r'(--[\w-]+): ([^;]+);', block))

    def _application_colours(self, selector):
        text = (self.CSS / 'bs_variables.css').read_text(encoding='utf-8')
        return dict(re.findall(r'(--[\w-]+): ([^;]+);', text.split(f'{selector} {{')[1].split('\n}')[0]))

    def test_the_dark_theme_is_the_one_of_the_application(self):
        application = self._application_colours('html[data-theme="dark"]')
        copied = self._dark_colours()
        assert copied == {name: application[name] for name in copied}

    def test_no_dark_colour_is_forgotten(self):
        """A colour that changes with the theme and is not repeated would keep its light value at night."""
        text = (self.CSS / 'public_page.css').read_text(encoding='utf-8')
        light, dark = self._application_colours(':root'), self._application_colours('html[data-theme="dark"]')
        waiting, used = set(re.findall(r'var\((--[\w-]+)\)', text)), set()
        while waiting:  # a token can be made of others
            name = waiting.pop()
            used.add(name)
            waiting |= set(re.findall(r'var\((--[\w-]+)\)', light[name])) - used
        assert {name for name in used if name in dark} - set(self._dark_colours()) == set()
