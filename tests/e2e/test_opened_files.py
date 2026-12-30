"""Browser end-to-end tests: what a member stores opens as a file, never as a page of the app."""

import io

import pytest
from PIL import Image

pytestmark = pytest.mark.e2e

_PAGE = b'<!DOCTYPE html><title>changed</title><body><script>document.title = "ran"</script>'


@pytest.fixture
def attach(logged_in_page, live_server_url):
    """attach(name, content) -> address of a new attachment of an observation session."""
    request = logged_in_page.request
    created = request.post(f'{live_server_url}/api/observation-sessions', data={'date': '2026-03-14'})
    assert created.ok, created.text()
    session_id = created.json()['data']['id']

    def _attach(name, content):
        answer = request.post(
            f'{live_server_url}/api/observation-sessions/{session_id}/attachments',
            multipart={'file': {'name': name, 'mimeType': 'text/html', 'buffer': content}},
        )
        assert answer.ok, answer.text()
        return f'{live_server_url}/api/observation-sessions/attachments/{answer.json()["data"]["filename"]}'

    yield _attach
    request.delete(f'{live_server_url}/api/observation-sessions/{session_id}')


@pytest.mark.parametrize('name', ['log.txt', 'a' * 195 + '.html' + '-log.txt'])
def test_a_text_attachment_opens_as_text(logged_in_page, attach, name):
    """Its content is shown as it is, whatever it holds and however long its name is."""
    page = logged_in_page
    page.goto(attach(name, _PAGE))
    assert page.title() not in ('changed', 'ran')
    assert '<script>' in page.inner_text('body')


def test_a_picture_still_opens_in_its_own_tab(logged_in_page, attach):
    """The policy that keeps files from running does not keep a picture from being shown."""
    page = logged_in_page
    picture = io.BytesIO()
    Image.new('RGB', (320, 200), (20, 30, 60)).save(picture, format='PNG')
    page.goto(attach('guiding.png', picture.getvalue()))
    assert page.evaluate('document.images[0].naturalWidth') == 320


def test_an_export_is_still_downloaded(logged_in_page, live_server_url):
    """The app starts some downloads by going to their address."""
    page = logged_in_page
    with page.expect_download() as download:
        page.evaluate("window.location.href = '/api/config/export'")
    assert download.value.suggested_filename == 'config.json'


def test_a_generated_avatar_is_still_drawn(logged_in_page):
    """An SVG made by the server is shown in the pages under the same policy as any other file."""
    size = logged_in_page.evaluate("""async () => {
        const image = new Image();
        image.src = userAvatarUrl(currentUser);
        await image.decode();
        return [image.naturalWidth, image.naturalHeight];
    }""")
    assert min(size) > 0
