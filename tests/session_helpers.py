"""Signing a test client in without going through the sign-in page."""

import secrets
from collections.abc import MutableMapping
from types import SimpleNamespace
from typing import Any

# An account that is no longer there: deleted, or absent from a restored backup
MISSING_ACCOUNT = SimpleNamespace(user_id='deleted-user-id', username='deleted', role='user', session_version='')


def fill_session(session: MutableMapping[str, Any], user: Any) -> None:
    """Give ``session`` what a sign-in as ``user`` writes in it (utils/account_sessions.py)."""
    session['user_id'] = user.user_id
    session['username'] = user.username
    session['role'] = user.role
    session['session_id'] = secrets.token_urlsafe(9)
    session['session_version'] = user.session_version
