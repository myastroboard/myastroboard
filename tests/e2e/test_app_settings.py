"""Browser end-to-end tests: the reverse proxy section of App settings -> Configuration."""

import pytest

from utils import app_settings

pytestmark = pytest.mark.e2e

PHONE = {'width': 390, 'height': 844}


@pytest.fixture
def proxy_section(page, live_server_url, login):
    """The section, opened through a proxy: a page whose requests carry X-Forwarded-For."""
    saved = dict(app_settings.get_app_settings())
    page.set_extra_http_headers({'X-Forwarded-For': '203.0.113.7'})
    login(page, live_server_url)
    page.evaluate("window.location.hash = 'parameters/configuration'")
    page.wait_for_selector('#app-setting-proxy-use-seen', state='visible')
    yield page
    app_settings.save_app_settings(saved)


def _save(page):
    with page.expect_response(
        lambda response: response.url.endswith('/api/admin/app-settings') and response.request.method == 'POST'
    ) as answer:
        page.click('#save-app-settings-proxy')
    return answer.value


def test_the_proxy_of_the_page_is_added_in_one_click(proxy_section):
    """The page names the proxy it came through; the restart is asked once the change is saved, not before."""
    page = proxy_section
    banner = page.locator('#restart-required-banner')
    assert '127.0.0.1' in page.locator('#app-setting-proxy-seen').inner_text()
    assert banner.is_hidden()

    page.fill('#app-setting-proxy-addresses', '172.18.0.1/16')
    page.click('#app-setting-proxy-use-seen')
    page.check('#app-setting-trust-proxy')
    assert _save(page).ok

    banner.wait_for(state='visible')
    page.wait_for_function(
        "document.getElementById('app-setting-proxy-addresses').value === '172.18.0.0/16, 127.0.0.1'"
    )
    assert page.locator('#app-setting-proxy-use-seen').count() == 0

    # On a phone the restart button keeps its whole label
    page.set_viewport_size(PHONE)
    button = page.locator('#btn-restart-app')
    assert button.evaluate('b => b.scrollWidth <= b.clientWidth && b.clientWidth > 2 * b.clientHeight')


def test_a_refused_address_stays_in_the_field(proxy_section):
    """A typing mistake is corrected in place."""
    page = proxy_section
    page.fill('#app-setting-proxy-addresses', '192.168.1.300')
    assert _save(page).status == 400
    page.wait_for_function("document.body.innerText.includes('Invalid proxy address')")
    assert page.input_value('#app-setting-proxy-addresses') == '192.168.1.300'
    assert page.locator('#restart-required-banner').is_hidden()
