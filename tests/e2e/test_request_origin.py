"""Browser end-to-end tests: another page open in the same browser cannot act on the dashboard.

What a browser really sends (Sec-Fetch-Site, Origin, the session cookie on another port of the same
host) is the subject here, which Flask's test client can only imitate.
"""

import threading
from contextlib import contextmanager

import pytest
from werkzeug.serving import make_server
from werkzeug.wrappers import Response

pytestmark = pytest.mark.e2e

# Resolved to this computer by the browser below. Unlike 127.0.0.1, a browser does not consider a
# plain-HTTP page there secure and sends no Sec-Fetch-Site: a board on a home network.
LAN_HOST = 'nas.board.test'


@contextmanager
def _serve(wsgi_app):
    """Serve ``wsgi_app`` on a free local port, and yield the port."""
    server = make_server('127.0.0.1', 0, wsgi_app, threaded=True)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server.server_port
    finally:
        server.shutdown()
        thread.join(timeout=5)


@pytest.fixture(scope='module')
def other_service_port():
    """Another service of the same machine, serving an ordinary page."""
    with _serve(Response('<!DOCTYPE html><title>Other service</title>', mimetype='text/html')) as port:
        yield port


@pytest.fixture
def lan_page(playwright):
    browser = playwright.chromium.launch(args=[f'--host-resolver-rules=MAP {LAN_HOST} 127.0.0.1'])
    yield browser.new_context().new_page()
    browser.close()


def _sign_in_with_the_form(page, base_url):
    page.goto(f'{base_url}/login')
    page.fill('#username', 'admin')
    page.fill('#password', 'admin')
    page.click('#login-btn')
    page.wait_for_selector('.main-tab-btn.active', state='visible')


def _is_signed_in(page, base_url):
    page.goto(f'{base_url}/api/auth/status')
    return page.evaluate('JSON.parse(document.body.innerText).authenticated')


def _sign_out_from_elsewhere(page, other_url, board_url):
    """Open the other service's page and let it send the sign-out request in every way a page can."""
    page.goto(other_url)
    page.evaluate(
        """async (url) => {
            await fetch(url, { method: 'POST', mode: 'no-cors', credentials: 'include' }).catch(() => null);
            await fetch(url, { method: 'POST', credentials: 'include', headers: { 'X-MyAstroBoard-Request': '1' } })
                .catch(() => null);
            const frame = document.createElement('iframe');
            frame.name = 'target';
            document.body.appendChild(frame);
            const form = document.createElement('form');
            form.method = 'post';
            form.action = url;
            form.target = 'target';
            document.body.appendChild(form);
            await new Promise((resolve) => { frame.onload = resolve; form.submit(); setTimeout(resolve, 3000); });
        }""",
        f'{board_url}/api/auth/logout',
    )


def test_another_port_of_this_computer_cannot_write(logged_in_page, live_server_url, other_service_port):
    page = logged_in_page
    _sign_out_from_elsewhere(page, f'http://127.0.0.1:{other_service_port}/', live_server_url)
    assert _is_signed_in(page, live_server_url)


def test_another_port_cannot_read_an_answer(logged_in_page, live_server_url, other_service_port):
    page = logged_in_page
    page.goto(f'http://127.0.0.1:{other_service_port}/')
    outcome = page.evaluate(
        """(url) => fetch(url, { credentials: 'include' }).then((r) => r.text(), () => 'blocked')""",
        f'{live_server_url}/api/auth/status',
    )
    assert outcome == 'blocked'


def test_home_network_address_over_plain_http(lan_page, live_server_url, other_service_port):
    """No Sec-Fetch-Site there: the app signs in and works, the other port is still refused."""
    board_url = f'http://{LAN_HOST}:{live_server_url.rsplit(":", 1)[1]}'
    _sign_in_with_the_form(lan_page, board_url)
    _sign_out_from_elsewhere(lan_page, f'http://{LAN_HOST}:{other_service_port}/', board_url)
    assert _is_signed_in(lan_page, board_url)


def test_plain_http_proxy_that_rewrites_the_host(lan_page):
    """A proxy left at its defaults forwards its own upstream name: signing in and out still works."""
    from app import app as flask_app

    def rewriting_proxy(environ, start_response):
        environ['HTTP_HOST'] = 'myastroboard:5000'
        return flask_app.wsgi_app(environ, start_response)

    with _serve(rewriting_proxy) as port:
        board_url = f'http://{LAN_HOST}:{port}'
        _sign_in_with_the_form(lan_page, board_url)
        assert _is_signed_in(lan_page, board_url)
        lan_page.goto(f'{board_url}/')
        assert lan_page.evaluate("fetch('/api/auth/logout', { method: 'POST' }).then((r) => r.status)") == 200
        # Read from another tab: the dashboard leaves for the sign-in page on its own once signed out
        assert not _is_signed_in(lan_page.context.new_page(), board_url)
        lan_page.context.close()  # no page keeps polling the proxy being stopped


def test_backup_button_downloads_and_stays_on_the_page(logged_in_page):
    page = logged_in_page
    address = page.url
    with page.expect_download(timeout=60000) as download:
        page.evaluate('downloadBackup()')
    assert download.value.suggested_filename.startswith('myastroboard_backup_')
    assert page.url == address
