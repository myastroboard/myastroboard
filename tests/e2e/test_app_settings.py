"""Browser end-to-end tests of App settings: the three sub-tabs that replaced Configuration, the identity
of the instance, and the reverse proxy section."""

import io

import pytest
from PIL import Image

from utils import app_settings, instance_identity

pytestmark = pytest.mark.e2e

PHONE = {'width': 390, 'height': 844}


@pytest.fixture
def proxy_section(page, live_server_url, login):
    """The section, opened through a proxy: a page whose requests carry X-Forwarded-For."""
    saved = dict(app_settings.get_app_settings())
    page.set_extra_http_headers({'X-Forwarded-For': '203.0.113.7'})
    login(page, live_server_url)
    page.evaluate("window.location.hash = 'parameters/network'")
    page.wait_for_selector('#app-setting-proxy-use-seen', state='visible')
    yield page
    app_settings.save_app_settings(saved)


@pytest.fixture
def admin_page(page, live_server_url, login):
    """App settings as they were before the test, and back to it afterwards."""
    saved = dict(app_settings.get_app_settings())
    login(page, live_server_url)
    yield page
    instance_identity.remove_logo()
    app_settings.save_app_settings(saved)


def _open_sub_tab(page, name):
    page.evaluate("name => { switchMainTab('parameters'); switchSubTab('parameters', name); }", name)
    page.wait_for_selector(f'#{name}-subtab', state='visible')


@pytest.mark.parametrize(
    'sub_tab, fields',
    [
        ('skytonight-settings', ['#altitude-min', '#save-advanced', '#run-now', '#app-setting-tns-name']),
        (
            'sharing',
            [
                '#app-setting-instance-name',
                '#feature-community-wrapper',
                '#app-setting-public-pages',
                '#btn-strip-picture-metadata',
            ],
        ),
        ('network', ['#app-setting-trust-proxy', '#app-setting-vapid-email', '#mqtt-connection-add']),
    ],
)
def test_each_setting_is_in_the_sub_tab_of_its_subject(admin_page, sub_tab, fields):
    """The Configuration page is split by subject, and no setting was lost on the way."""
    page = admin_page
    _open_sub_tab(page, sub_tab)
    for field in fields:
        assert page.locator(field).is_visible(), field


def test_an_old_link_to_configuration_still_opens(admin_page):
    """A bookmark of the former sub-tab opens the first of the three that replaced it."""
    page = admin_page
    page.evaluate("window.location.hash = 'parameters/configuration'")
    page.wait_for_selector('#skytonight-settings-subtab', state='visible')
    assert page.locator('#parameters-tab .sub-tab-content.active').count() == 1


def test_the_identity_of_the_instance_shows_without_a_reload(admin_page):
    """Name, description and logo appear in the page as soon as they are saved, and go the same way."""
    page = admin_page
    page.evaluate('window.__samePage = true')
    _open_sub_tab(page, 'sharing')

    page.fill('#app-setting-instance-name', 'Club <b>Orion</b>')
    page.fill('#app-setting-instance-description', 'Open to everyone')
    page.click('#save-app-settings-instance')
    page.wait_for_function("document.title.startsWith('Club <b>Orion</b> - ')")
    assert page.locator('.hero .instance-name').inner_text() == 'Club <b>Orion</b>'
    assert page.locator('.community-instance .instance-description').text_content() == 'Open to everyone'
    assert page.evaluate("document.querySelector('meta[name=\"apple-mobile-web-app-title\"]').content").startswith(
        'Club'
    )

    logo = io.BytesIO()
    Image.new('RGB', (64, 64), 'orange').save(logo, 'PNG')
    page.set_input_files(
        '#app-setting-instance-logo', {'name': 'logo.png', 'mimeType': 'image/png', 'buffer': logo.getvalue()}
    )
    page.wait_for_selector('.hero img.instance-logo')
    icons = "[...document.querySelectorAll('link[rel=\"icon\"]')].map(link => link.getAttribute('href'))"
    assert all(address.startswith('/instance/icon-') for address in page.evaluate(icons))

    page.click('#btn-remove-instance-logo')
    page.wait_for_selector('.hero img.instance-logo', state='detached')
    assert all(address.startswith('/static/') for address in page.evaluate(icons))
    assert page.evaluate('window.__samePage') is True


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
