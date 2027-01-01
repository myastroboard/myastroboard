"""Browser end-to-end tests for the public page: what its owner does with it, and what a visitor sees.

The member shows all their pictures or none, and excludes the ones they want to keep to themselves. The
visitor has no account, and the page must work for them without JavaScript, menus included.
"""

import io
import re

import pytest
from PIL import Image
from playwright.sync_api import expect

from blueprints import public_page as visitor_routes
from community import public_page
from observation import astrodex
from utils import app_settings, image_thumbnails
from utils.auth import user_manager
from utils.i18n_utils import LANGUAGE_NAMES, I18nManager

pytestmark = pytest.mark.e2e

SLUG = 'night-garden'
PICTURES = {
    'M 31': ('Spiral Galaxy', 'Andromeda'),
    'M 42': ('Emission Nebula', 'Orion'),
    'M 45': ('Open Cluster', 'Taurus'),
}


@pytest.fixture
def gallery(monkeypatch, tmp_path):
    """Public pages allowed by the admin, and three pictures in the Astrodex of the default account."""
    monkeypatch.setattr(astrodex, 'ASTRODEX_IMAGES_DIR', str(tmp_path))
    app_settings.save_app_settings({**app_settings.get_app_settings(), 'public_pages_enabled': True})
    for clear in (public_page.clear_caches, visitor_routes.clear_limits, image_thumbnails.clear_cache):
        clear()
    user_id = user_manager.get_user_by_username('admin').user_id
    picture = io.BytesIO()
    Image.new('RGB', (600, 400), (20, 40, 90)).save(picture, format='JPEG')
    for number, (name, (kind, constellation)) in enumerate(PICTURES.items()):
        filename = f'{user_id}_{number:08d}-0000-0000-0000-000000000000.jpg'
        (tmp_path / filename).write_bytes(picture.getvalue())
        item = astrodex.create_astrodex_item(user_id, {'name': name, 'type': kind, 'constellation': constellation})
        astrodex.add_picture_to_item(user_id, item['id'], {'filename': filename, 'date': f'2026-10-0{number + 1}'})
    yield user_id
    public_page.clear_caches()
    visitor_routes.clear_limits()


@pytest.fixture
def visitor(browser, live_server_url):
    """Somebody without an account, whose browser runs no script."""
    context = browser.new_context(java_script_enabled=False, locale='en-GB')
    page = context.new_page()
    page.goto(f'{live_server_url}/u/{SLUG}')
    yield page
    context.close()


def _names(page):
    return page.locator('.pp-gallery strong').all_inner_texts()


def _open_editor(page):
    page.evaluate("switchMainTab('my-settings'); switchSubTab('my-settings', 'profile')")
    page.locator('#public-page-editor').scroll_into_view_if_needed()


def test_opening_the_page_asks_first_then_shows_all_but_the_excluded(gallery, logged_in_page, visitor):
    """Nothing is public before the member confirms, then everything is, except what they exclude."""
    page = logged_in_page
    questions = []
    page.on('dialog', lambda dialog: (questions.append(dialog.message), dialog.accept()))
    assert _names(visitor) == []

    _open_editor(page)
    page.locator('#public-page-open').check()
    page.fill('#public-page-slug', SLUG)
    page.get_by_role('button', name='Save the page').click()
    expect(page.get_by_role('link', name='See the page')).to_be_visible()
    assert len(questions) == 1 and '3' in questions[0]
    visitor.reload()
    assert _names(visitor) == ['M 45', 'M 42', 'M 31']

    page.get_by_role('button', name='Excluded pictures').click()
    tile = page.locator('.public-picker-tile', has_text='M 42')
    tile.locator('input').check()
    expect(tile).to_have_class(re.compile('is-excluded'))
    page.locator('#public-picker-only').check()
    expect(page.locator('.public-picker-tile:visible')).to_have_count(1)
    visitor.reload()
    assert _names(visitor) == ['M 45', 'M 31']


def test_the_form_of_a_picture_has_the_box(gallery, page, live_server_url, login, visitor):
    """In the Astrodex, a member with an open page excludes a picture while they edit it."""
    user_manager.update_public_page(gallery, {'enabled': True, 'slug': SLUG})
    login(page, live_server_url)
    page.evaluate("switchMainTab('astrodex')")
    page.locator('.astrodex-card-title', has_text='M 42').click()
    page.locator('[data-action="edit-picture"]').click()
    page.locator('#edit-picture-public-excluded').check()
    page.locator('#edit-picture-form button[type="submit"]').click()
    expect(page.locator('.public-excluded-badge')).to_be_attached()
    visitor.reload()
    assert _names(visitor) == ['M 45', 'M 31']


def test_without_an_open_page_the_form_says_nothing_about_it(gallery, logged_in_page):
    """The box would mean nothing to a member who has no public page."""
    page = logged_in_page
    page.evaluate("switchMainTab('astrodex')")
    page.locator('.astrodex-card-title', has_text='M 42').click()
    page.locator('[data-action="edit-picture"]').click()
    expect(page.locator('#edit-picture-form')).to_be_visible()
    expect(page.locator('#edit-picture-public-excluded')).to_have_count(0)
    expect(page.locator('[data-action="toggle-public-picture"]')).to_have_count(0)


def test_a_visitor_filters_sorts_and_changes_language_without_script(gallery, visitor):
    """The menus are links: they keep what was already chosen, and the language follows from one to the next."""
    user_manager.update_public_page(gallery, {'enabled': True, 'slug': SLUG})
    visitor.reload()

    visitor.locator('.pp-toolbar summary').nth(2).click()
    visitor.get_by_role('link', name='By name').click()
    assert _names(visitor) == ['M 31', 'M 42', 'M 45']

    visitor.locator('.pp-toolbar summary').nth(1).click()
    visitor.locator('.pp-toolbar').get_by_role('link', name='Orion').click()
    assert _names(visitor) == ['M 42']

    visitor.locator('.pp-header summary').click()
    visitor.get_by_role('link', name=LANGUAGE_NAMES['fr']).click()
    assert visitor.locator('html').get_attribute('lang') == 'fr'
    assert _names(visitor) == ['M 42']
    kind = I18nManager('fr').t('skytonight.type_emission_nebula')
    assert visitor.locator('.pp-gallery').get_by_text(kind).count() == 1
