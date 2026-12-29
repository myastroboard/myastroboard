"""Browser end-to-end tests: a picture the server does not accept is refused with its reason."""

import io

import pytest
from PIL import Image

from tests.utils.picture_files import webp_announcing

pytestmark = pytest.mark.e2e


@pytest.fixture
def picture_form(logged_in_page, live_server_url):
    """The "add a picture" form of a new Astrodex object."""
    page = logged_in_page
    created = page.request.post(f'{live_server_url}/api/astrodex/items', data={'name': 'M 42'})
    assert created.ok, created.text()
    page.click('.main-tab-btn[data-tab="astrodex"]')
    page.wait_for_function('astrodexData?.items?.length > 0')
    page.evaluate('showAddPictureModal(astrodexData.items[0].id)')
    page.wait_for_selector('#add-picture-form', state='visible')
    yield page
    page.request.delete(f'{live_server_url}/api/astrodex/items/{created.json()["item"]["id"]}')


def _send(page, name, data):
    page.set_input_files('#picture-file', {'name': name, 'mimeType': 'image/webp', 'buffer': data})
    page.click('#add-picture-form button[type="submit"]')


def _text(page, key):
    return page.evaluate('key => i18n.t(key, { max_mb: 100 })', key)


def test_the_page_says_why_a_picture_is_refused(picture_form):
    """Too many pixels, or not a picture: the member learns which, and can choose another file."""
    page = picture_form
    for data, key in (
        (webp_announcing(12_000, 12_000), 'upload.error_picture_too_large'),
        (b'not a picture', 'upload.error_picture_invalid'),
    ):
        _send(page, 'mosaic.webp', data)
        page.get_by_text(_text(page, key)).first.wait_for(state='visible')
        assert page.is_enabled('#add-picture-form button[type="submit"]')


def test_a_file_that_is_too_large_is_not_sent(picture_form):
    """The page checks the size itself: nothing is sent for minutes only to be refused."""
    page = picture_form
    sent = []
    page.on('request', lambda request: sent.append(request.url) if '/api/astrodex/upload' in request.url else None)
    page.set_input_files('#picture-file', {'name': 'big.webp', 'mimeType': 'image/webp', 'buffer': b'picture'})
    page.eval_on_selector(
        '#picture-file', "input => Object.defineProperty(input.files[0], 'size', { value: MAX_UPLOAD_BYTES + 1 })"
    )
    page.click('#add-picture-form button[type="submit"]')
    page.get_by_text(_text(page, 'upload.error_file_too_large')).first.wait_for(state='visible')
    assert not sent


def test_an_ordinary_picture_is_stored_and_shown(picture_form):
    """The checks do not get in the way of a normal upload."""
    page = picture_form
    picture = io.BytesIO()
    Image.new('RGB', (800, 600), (20, 30, 60)).save(picture, format='WEBP')
    with page.expect_response(lambda answer: answer.url.endswith('/api/astrodex/upload')) as answer:
        _send(page, 'orion.webp', picture.getvalue())
    page.wait_for_selector('#add-picture-form', state='hidden')
    page.wait_for_function(
        "name => [...document.images].some(image => image.src.includes(name) && image.naturalWidth > 0)",
        arg=answer.value.json()['filename'],
    )
