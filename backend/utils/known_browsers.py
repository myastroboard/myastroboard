"""Browsers that completed a sign-in to an account before.

Failed sign-ins are counted per address, and one address can stand for many people: a household, or
every visitor when the server sees a proxy, a tunnel or the Docker gateway instead of them. Mistakes
made there by somebody else must not keep a member out. A browser that signed in therefore gets a
signed cookie, and from then on a count of its own.

The cookie opens nothing: the password and the code are asked as usual, with the same number of
attempts, and the known browsers of an account share a limit as those of one address do. It holds a
random id only, and is signed for one account name, which it does not show.
"""

import secrets
from datetime import timedelta

from flask import Response, current_app, request
from itsdangerous import BadData, URLSafeTimedSerializer

from utils.auth import username_key

COOKIE_NAME = 'myastroboard_known_browser'
# Counted from the last sign-in
COOKIE_LIFETIME = timedelta(days=365)


def _serializer(username: str) -> URLSafeTimedSerializer:
    secret_key = current_app.secret_key
    if not secret_key:  # pragma: no cover - app.py always sets one
        raise RuntimeError('The application has no secret key')
    return URLSafeTimedSerializer(secret_key, salt=f'known-browser|{username_key(username)}')


def known_browser(username: str) -> str | None:
    """The id of the current browser when this account signed in from it before, else None."""
    cookie = request.cookies.get(COOKIE_NAME)
    if not cookie:
        return None
    try:
        browser = _serializer(username).loads(cookie, max_age=int(COOKIE_LIFETIME.total_seconds()))
    except BadData:
        return None
    return browser if isinstance(browser, str) else None


def remember_browser(response: Response, username: str) -> None:
    """Make the current browser a known one of the account: call only once its sign-in is complete."""
    session_cookie = current_app.session_interface
    response.set_cookie(
        COOKIE_NAME,
        str(_serializer(username).dumps(secrets.token_urlsafe(9))),
        max_age=COOKIE_LIFETIME,
        path=session_cookie.get_cookie_path(current_app),
        secure=session_cookie.get_cookie_secure(current_app),
        httponly=True,
        samesite='Lax',
    )
