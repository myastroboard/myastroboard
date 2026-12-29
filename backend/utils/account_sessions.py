"""What a signed-in session holds, and when it stops being accepted.

The session is a signed cookie: once sent, the server cannot take it back, and a copy of it works
from any browser. Each account therefore keeps what its sessions are compared with on every request
(``utils.auth.get_current_user``):

- ``session_version``, copied into the session at sign-in. ``User.renew_sessions()`` gives the account
  a new one, which ends every session opened before: after a new password, a second factor, a limit to
  the local network, a new account name, a stricter sign-in policy, a restored backup;
- ``ended_sessions``, the ids of the sessions signed out one by one.

The account itself is found by ``user_id``: a name can be given to another account later.
"""

import math
import secrets
import time
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

from flask import session

if TYPE_CHECKING:
    from utils.auth import User

# "Remember me": how long a cookie is accepted after it was last sent (PERMANENT_SESSION_LIFETIME)
SESSION_LIFETIME = timedelta(days=30)

# A signed-out session is remembered a little longer than its cookie can last. An answer already on
# its way at sign-out may still have sent the cookie again.
_ENDED_SESSION_TTL_S = (SESSION_LIFETIME + timedelta(days=1)).total_seconds()

# Signed-out sessions kept per account. Past it, none is forgotten: every session of the account ends.
MAX_ENDED_SESSIONS = 500

_ID_KEY = 'session_id'
_VERSION_KEY = 'session_version'
_RENEWED_KEY = 'renewed_on'


# --- What an account stores --------------------------------------------------------------------


def new_session_version() -> str:
    """A value no session of the account ever held.

    Random rather than counted: an account restored from a backup would come back on a count that
    old sessions already know.
    """
    return secrets.token_urlsafe(16)


def stored_session_version(value: Any) -> str:
    """The version stored on an account; '' for an account whose sessions were never renewed."""
    return value if isinstance(value, str) else ''


def stored_ended_sessions(value: Any) -> dict[str, int]:
    """The signed-out sessions stored on an account (``{session id: time it can be forgotten}``),
    without the malformed entries."""
    if not isinstance(value, dict):
        return {}
    return {
        session_id: int(forget_at)
        for session_id, forget_at in value.items()
        if isinstance(session_id, str)
        and isinstance(forget_at, (int, float))
        and not isinstance(forget_at, bool)
        and math.isfinite(forget_at)
    }


def with_ended_session(ended: dict[str, int], session_id: str) -> dict[str, int] | None:
    """``ended`` plus ``session_id``, less what can be forgotten. None when there is no room left."""
    now = time.time()
    kept = {known: forget_at for known, forget_at in ended.items() if forget_at > now}
    if len(kept) >= MAX_ENDED_SESSIONS:
        return None
    kept[session_id] = int(now + _ENDED_SESSION_TTL_S)
    return kept


def account_without_sessions(record: dict[str, Any]) -> dict[str, Any]:
    """A stored account as a restore writes it: no session opened before the restore is accepted, and
    the browsers they were opened in no longer get its notifications."""
    return {**record, 'session_version': new_session_version(), 'ended_sessions': {}, 'push_subscriptions': []}


# --- The current session -------------------------------------------------------------------------


def open_session(user: User, remember_me: bool = False) -> None:
    """Sign the browser in as ``user``. Nothing of a previous session is kept."""
    session.clear()
    # Set first, so that the cookie is created with the right expiration
    session.permanent = remember_me
    session['user_id'] = user.user_id
    session['username'] = user.username
    session['role'] = user.role
    session[_ID_KEY] = secrets.token_urlsafe(9)
    session[_VERSION_KEY] = user.session_version


def session_id() -> str | None:
    """The id of the current session, None when it has none."""
    value = session.get(_ID_KEY)
    return value if isinstance(value, str) else None


def session_version() -> str | None:
    """The version of the account the current session was opened with, None when it has none."""
    value = session.get(_VERSION_KEY)
    return value if isinstance(value, str) else None


def is_open_for(user: User) -> bool:
    """True while the current session is one ``user`` still accepts.

    A session without a version was opened by an earlier version of the application: it is refused,
    since nothing tells what happened to the account in the meantime.
    """
    return (
        session.get('user_id') == user.user_id
        and session_version() == user.session_version
        and session_id() is not None
        and session_id() not in user.ended_sessions
    )


def keep_open(changed: User) -> None:
    """Keep the current session through a change made from it that ended the sessions of the account.

    ``changed`` is the copy that change returned. Only a session that was open right before it is
    kept: one ended meanwhile, by a password reset for example, stays ended.
    """
    previous = changed.previous_session_version
    if previous is not None and session.get('user_id') == changed.user_id and session_version() == previous:
        session[_VERSION_KEY] = changed.session_version
        session['username'] = changed.username


def extend_remembered_session() -> None:
    """Once a day, send the cookie of a remembered session again: its lifetime runs from the last visit.

    Not on every answer: one that left before a sign-out or a password change would put the previous
    cookie back in the browser.
    """
    today = datetime.now(UTC).date().isoformat()
    if session.permanent and session.get(_RENEWED_KEY) != today:
        session[_RENEWED_KEY] = today
