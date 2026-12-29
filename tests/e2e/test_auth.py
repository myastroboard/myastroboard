"""Browser end-to-end tests for the login/logout session lifecycle.

Covers behavior that only exists in a real browser + real server round-trip
(session cookies, server-side redirects) - not something Flask's test client
fixtures (`client`, `client_admin`) exercise, since those inject a session
directly rather than going through the real login form.
"""

import re

import pyotp
import pytest

pytestmark = pytest.mark.e2e


def test_login_with_correct_credentials_redirects_to_dashboard(page, live_server_url):
    """Exercises the real `<form>` submit path (fixtures elsewhere use a faster
    API-based login instead - see conftest.py's `_login`)."""
    page.goto(f"{live_server_url}/login")
    page.fill("#username", "admin")
    page.fill("#password", "admin")
    page.click("#login-btn")

    page.wait_for_url(re.compile(r"/$"))
    page.wait_for_selector(".main-tab-btn.active", state="visible")
    assert not re.search(r"/login", page.url)


def test_login_with_wrong_password_shows_inline_error(page, live_server_url):
    page.goto(f"{live_server_url}/login")
    page.fill("#username", "admin")
    page.fill("#password", "not-the-real-password")
    page.click("#login-btn")

    page.wait_for_selector("#error-message.show", state="visible")

    assert page.locator("#error-message").inner_text().strip() != ""
    # A failed attempt must not navigate away from the login page.
    assert re.search(r"/login$", page.url)


def test_logout_ends_the_session_and_blocks_dashboard_access(logged_in_page, live_server_url):
    page = logged_in_page

    page.click("#logout-btn")
    page.wait_for_url(re.compile(r"/login"))

    # The session cookie must actually be invalidated server-side: a fresh
    # request for the dashboard should bounce back to /login, not render it.
    page.goto(f"{live_server_url}/")
    page.wait_for_url(re.compile(r"/login"))
    assert re.search(r"/login$", page.url)


def _open_security_settings(page):
    page.evaluate("switchMainTab('my-settings'); switchSubTab('my-settings', 'security');")
    page.wait_for_selector("#security-current-password", state="visible")


def test_a_password_change_signs_the_other_browser_out_and_keeps_this_one(
    browser, page, live_server_url, login, request
):
    other_context = browser.new_context()
    request.addfinalizer(other_context.close)
    other = other_context.new_page()
    login(other, live_server_url)
    login(page, live_server_url)

    _open_security_settings(page)
    page.fill("#security-current-password", "admin")
    page.fill("#security-new-password", "a-new-password")
    page.fill("#security-confirm-password", "a-new-password")
    page.press("#security-confirm-password", "Enter")
    page.wait_for_selector("#security-password-message.alert-success", state="visible")

    page.reload()
    page.wait_for_selector("#logout-btn", state="visible")
    assert not re.search(r"/login", page.url)

    other.goto(f"{live_server_url}/")
    other.wait_for_url(re.compile(r"/login$"))
    # The sign-in page is served, not redirected back to the dashboard
    other.wait_for_selector("#login-form", state="visible")


def test_a_sign_out_the_server_refuses_is_reported_then_completed(logged_in_page):
    """The sign-in page would let the user believe the session is over."""
    page = logged_in_page
    page.route("**/api/auth/logout", lambda route: route.fulfill(status=500, json={"error": "Internal server error"}))

    page.click("#logout-btn")
    page.wait_for_selector("text=The server did not confirm the sign-out", state="visible")
    assert not re.search(r"/login", page.url)

    page.unroute("**/api/auth/logout")
    page.reload()
    page.wait_for_url(re.compile(r"/login$"))
    assert page.evaluate("isSignOutPending()") is False


def test_a_sign_out_without_connection_is_shown_as_pending_then_completed(browser, live_server_url, login, request):
    # No service worker: it would answer in place of the routes below
    context = browser.new_context(service_workers="block")
    request.addfinalizer(context.close)
    page = context.new_page()
    login(page, live_server_url)
    page.route("**/api/auth/logout", lambda route: route.abort("internetdisconnected"))

    page.click("#logout-btn")
    page.wait_for_url(re.compile(r"/offline\.html$"))
    page.wait_for_selector("#sign-out-pending", state="visible")
    assert "signed out" in page.locator("#sign-out-pending").inner_text()

    page.unroute("**/api/auth/logout")
    page.click("#retry-connection-btn")
    page.wait_for_url(re.compile(r"/login$"))
    page.goto(f"{live_server_url}/")
    page.wait_for_url(re.compile(r"/login$"))


def test_the_offline_page_mentions_no_sign_out_when_none_was_asked(page, live_server_url):
    page.goto(f"{live_server_url}/offline.html")
    page.wait_for_function("document.querySelector('[data-i18n=\"pwa.offline_message\"]').textContent !== ''")
    assert page.locator("#sign-out-pending").is_hidden()


def test_two_factor_authentication_is_turned_on_with_the_password(page, live_server_url, login):
    from utils import security_settings

    security_settings.save_security_settings({"trusted_networks": ["192.168.1.0/24"], "two_factor_enabled": True})
    login(page, live_server_url)
    _open_security_settings(page)

    page.click("#security-2fa-enable-btn")
    page.wait_for_selector("#security-2fa-message.alert-danger", state="visible")

    page.fill("#security-2fa-enable-password", "not-the-password")
    page.click("#security-2fa-enable-btn")
    page.wait_for_function("document.getElementById('security-2fa-enable-password').value === ''")
    page.wait_for_selector("#security-2fa-message.alert-danger", state="visible")

    page.fill("#security-2fa-enable-password", "admin")
    page.press("#security-2fa-enable-password", "Enter")
    page.wait_for_selector("#totp-confirm-code", state="visible")
    secret = page.input_value("#totp-manual-secret")
    page.fill("#totp-confirm-code", pyotp.TOTP(secret).now())
    page.press("#totp-confirm-code", "Enter")

    page.wait_for_selector("#security-2fa-message.alert-success", state="visible")
    page.wait_for_selector("#security-2fa-disable-form", state="visible")
    assert page.request.get(f"{live_server_url}/api/auth/status").json()["totp_enabled"] is True
