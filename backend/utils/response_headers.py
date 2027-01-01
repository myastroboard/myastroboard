"""Tell the browser which answers are pages of the app, and which only carry data or files.

The app has a handful of pages (``PAGE_ENDPOINTS``). Everything else it answers - JSON, pictures,
videos, attachments, exports, error messages - holds content written by members, by a connected
device or by an external service. A browser opening such an address on its own must never treat
that content as a page of the app, with the session of the person looking at it:

- the declared type is final, the browser does not guess another one (``nosniff``);
- whatever the type, no script runs and nothing else is loaded (``DATA_POLICY``).

Neither changes how the app's own pages use these answers.

The pages anybody can read without an account (``blueprints/public_page.py``) have a policy of their
own: pictures and style sheets of this server, nothing else, and no script at all.
"""

import mimetypes

from flask import Response, request

# Endpoints whose answer is a page of the app, or one of the app's own files. Any other route is
# covered without having to be listed anywhere.
PAGE_ENDPOINTS = frozenset(
    {
        'index',
        'login_page',
        'privacy_notice_page',
        'offline_page',
        'static',
        'service_worker',
        'web_manifest',
        'web_manifest_localized',
        'robots_txt',
    }
)

# A picture or a video opened in its own tab still shows. The origin is kept because a browser
# loads such a video a second time, which it refuses to do from a page without origin.
DATA_POLICY = (
    "default-src 'none'; img-src 'self'; media-src 'self'; style-src 'unsafe-inline'; sandbox allow-same-origin"
)
_PUBLIC_POLICY = (
    "default-src 'none'; img-src 'self'; style-src 'self'; font-src 'self'; base-uri 'none'; form-action 'none'; "
)
# Another web site may only put the small "tonight's sky" frame in its pages: there is nothing to
# click by mistake in it
PUBLIC_PAGE_POLICIES = {
    'public_page.show_page': _PUBLIC_POLICY + "frame-ancestors 'none'",
    'public_page.show_sky': _PUBLIC_POLICY + 'frame-ancestors *',
}
# Browsers refuse to open their PDF viewer under a sandbox. The type alone is enough: a PDF is
# never read as a page.
_WITHOUT_POLICY = frozenset({'application/pdf'})

# With ``nosniff`` a script or a style sheet of the wrong type is not used at all, and some
# Windows computers declare another one for these.
for _extension, _type in (('.js', 'text/javascript'), ('.mjs', 'text/javascript'), ('.css', 'text/css')):
    mimetypes.add_type(_type, _extension)


def protect(response: Response) -> Response:
    """Add the headers described above to ``response``."""
    response.headers['X-Content-Type-Options'] = 'nosniff'
    public_policy = PUBLIC_PAGE_POLICIES.get(request.endpoint or '')
    if public_policy:
        response.headers['Content-Security-Policy'] = public_policy
        response.headers['Referrer-Policy'] = 'no-referrer'
    elif request.endpoint not in PAGE_ENDPOINTS and response.mimetype not in _WITHOUT_POLICY:
        response.headers['Content-Security-Policy'] = DATA_POLICY
    return response
