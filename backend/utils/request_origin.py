"""Which page a request was sent from: this app, or another one open in the same browser.

The browser attaches the session cookie to every request for this address, also when a page of
another service sends it (another port of the same machine, another site). Such a page must not act
in the name of the signed-in user, so writes are accepted from this app's own pages only
(``app.py``, ``refuse_other_pages``).

Three signals, in this order:

1. ``Sec-Fetch-Site``: the browser's own statement, which no page can change. Browsers send it to
   HTTPS and loopback addresses only.
2. ``APP_REQUEST_HEADER``, added to every write by the ``fetch()`` wrapper of
   ``static/js/api_helper.js``. Another page cannot add a header of its own without a permission
   this app never gives. It keeps the app usable over plain HTTP behind a proxy that rewrites the
   host name, where the third signal cannot match.
3. ``Origin``: scheme, host and port must be the ones this request was sent to.

A request with none of them does not come from a browser page (curl, the MyAstroDisplay screen,
MyAstroShine): it carries no session it was not given, and is left to the route's own checks.
"""

from urllib.parse import urlsplit

from flask import Response, jsonify, request

from utils.logging_config import get_logger

logger = get_logger(__name__)

APP_REQUEST_HEADER = 'X-MyAstroBoard-Request'

SAFE_METHODS = frozenset({'GET', 'HEAD', 'OPTIONS'})

# Downloads that build a whole archive on demand: a page elsewhere may link to the dashboard, but
# must not start these.
ARCHIVE_DOWNLOAD_ENDPOINTS = frozenset(
    {
        'admin.backup_download_api',
        'admin.logs_export_api',
        'auth.export_my_data',
        'auth.admin_export_user_data',
    }
)

REFUSED_ERROR = 'request_from_another_page'
REFUSED_ERROR_KEY = 'common.request_from_another_page'

_OWN_FETCH_SITES = frozenset({'same-origin', 'none'})  # 'none': typed address, bookmark
_DEFAULT_PORTS = {'http': 80, 'https': 443}
_LOGGED_VALUE_MAX_LENGTH = 200


def browser_scheme() -> str:
    """``https`` when the browser uses HTTPS as far as this request tells, else ``http``.

    The proxy's ``X-Forwarded-Proto`` counts even when the proxy headers are not trusted: callers
    use it to compare an address or to protect a cookie, for this browser only, and no other page
    can add the header to a request.
    """
    if request.is_secure:
        return 'https'
    announced = request.headers.get('X-Forwarded-Proto', '').split(',')[0].strip().lower()
    return 'https' if announced == 'https' else 'http'


def _parse_origin(value: str) -> tuple[str, str, int] | None:
    """``(scheme, host, port)`` of an http(s) address, or None when it is not one."""
    try:
        parts = urlsplit(value)
        port = parts.port
    except ValueError:
        return None
    if parts.scheme not in _DEFAULT_PORTS or not parts.hostname:
        return None
    return parts.scheme, parts.hostname, port or _DEFAULT_PORTS[parts.scheme]


def is_from_another_site() -> bool:
    """True when a browser page that is not part of this app sent the current request."""
    site = request.headers.get('Sec-Fetch-Site')
    if site is not None:
        return site.strip().lower() not in _OWN_FETCH_SITES
    if APP_REQUEST_HEADER in request.headers:
        return False
    origin = request.headers.get('Origin')
    if origin is None:
        return False
    sender = _parse_origin(origin)
    return sender is None or sender != _parse_origin(f'{browser_scheme()}://{request.host}')


def must_come_from_this_app() -> bool:
    """True for the requests another page may not send: every write, and the archive downloads."""
    return request.method not in SAFE_METHODS or request.endpoint in ARCHIVE_DOWNLOAD_ENDPOINTS


def refused_response() -> tuple[Response, int]:
    """The 403 answered to another page, with a log line that says why."""
    sender = request.headers.get('Origin') or request.headers.get('Sec-Fetch-Site') or ''
    logger.warning(
        f"Refused {request.method} {request.path[:_LOGGED_VALUE_MAX_LENGTH]!r}: sent by another page "
        f"({sender[:_LOGGED_VALUE_MAX_LENGTH]!r}) than this app's ({browser_scheme()}://{request.host})"
    )
    return jsonify({'error': REFUSED_ERROR, 'error_key': REFUSED_ERROR_KEY}), 403
