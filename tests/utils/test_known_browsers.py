"""Browsers an account signed in from before (utils/known_browsers.py): the cookie, and what it proves.

What it changes at sign-in is tested in tests/blueprints/test_auth.py.
"""

import time

import pytest
from flask import Response
from itsdangerous import URLSafeTimedSerializer

from app import app
from utils import known_browsers
from utils.known_browsers import COOKIE_NAME, known_browser, remember_browser


def _cookie_for(username, **request_options):
    """The ``Set-Cookie`` header of a completed sign-in."""
    with app.test_request_context('/', **request_options):
        response = Response()
        remember_browser(response, username)
        (header,) = response.headers.getlist('Set-Cookie')
        return header


def _known_as(cookie_value, username):
    """What is recognized in a request that carries this cookie."""
    with app.test_request_context('/', headers={'Cookie': f'{COOKIE_NAME}={cookie_value}'}):
        return known_browser(username)


def _value(header):
    return header.split(';')[0].partition('=')[2]


def test_a_browser_is_known_for_the_account_it_signed_in_to():
    value = _value(_cookie_for('Emeric'))
    assert _known_as(value, 'Emeric')
    assert _known_as(value, 'emeric') == _known_as(value, 'Emeric')
    assert _known_as(value, 'somebody-else') is None


def test_two_sign_ins_give_two_browsers():
    first, second = (_value(_cookie_for('emeric')) for _ in range(2))
    assert _known_as(first, 'emeric') != _known_as(second, 'emeric')


def test_without_a_cookie_no_browser_is_known():
    with app.test_request_context('/'):
        assert known_browser('emeric') is None


@pytest.mark.parametrize('value', ['', 'made-up', 'a.b.c', 'x' * 5000])
def test_a_cookie_the_server_did_not_sign_is_ignored(value):
    assert _known_as(value, 'emeric') is None


def test_a_cookie_signed_with_another_key_is_ignored():
    forged = URLSafeTimedSerializer('another key', salt='known-browser|emeric').dumps('browser')
    assert _known_as(forged, 'emeric') is None


def test_a_browser_is_forgotten_a_year_after_its_last_sign_in(monkeypatch):
    value = _value(_cookie_for('emeric'))
    signed_at = time.time()
    lifetime = known_browsers.COOKIE_LIFETIME.total_seconds()
    monkeypatch.setattr('time.time', lambda: signed_at + lifetime - 60)
    assert _known_as(value, 'emeric')
    monkeypatch.setattr('time.time', lambda: signed_at + lifetime + 60)
    assert _known_as(value, 'emeric') is None


def test_the_cookie_does_not_tell_whose_account_it_is():
    """It is no secret of the browser: neither the name nor the id of the account is in it."""
    with app.test_request_context('/'):
        serializer = URLSafeTimedSerializer(app.secret_key, salt='known-browser|emeric')
        ok, content = serializer.loads_unsafe(_value(_cookie_for('emeric')))
    assert ok
    assert isinstance(content, str) and len(content) == 12


def test_the_cookie_follows_the_rules_of_the_session_cookie():
    header = _cookie_for('emeric')
    assert 'HttpOnly' in header and 'SameSite=Lax' in header and 'Path=/' in header
    assert 'Secure' not in header
    assert 'Path=/myastroboard;' in _cookie_for('emeric', environ_overrides={'SCRIPT_NAME': '/myastroboard'}) + ';'


def test_the_cookie_is_secure_where_the_session_cookie_is(monkeypatch):
    monkeypatch.setattr(app.session_interface, 'get_cookie_secure', lambda _app: True)
    assert 'Secure' in _cookie_for('emeric')
