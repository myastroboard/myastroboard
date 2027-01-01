"""How large a request body may be, checked before any of it is read.

A JSON body becomes Python objects that take many times its size, and every request thread may
hold one, so what a route accepts stays close to what the app really sends:

- without a session (the sign-in page, a device), a small form;
- signed in, a comfortable margin over the largest document the app saves;
- the few routes that receive files, or the headers of a whole FITS folder, are listed below.

A body sent without its length is cut at the same limit while it is read.
"""

from typing import Any

from flask import jsonify, request, session

from utils.logging_config import get_logger
from utils.uploads import MAX_UPLOAD_BYTES, MULTIPART_MARGIN_BYTES

logger = get_logger(__name__)

ANONYMOUS_MAX_BYTES = 64 * 1024
DEFAULT_MAX_BYTES = 2 * 1024 * 1024
# At most 20,000 header records (fits_import.MAX_FRAMES): about 6 MB usually, 15 MB at most (every
# header value at the FITS limit of 68 characters), so a real folder is never refused.
FITS_IMPORT_MAX_BYTES = 16 * 1024 * 1024
FILE_MAX_BYTES = MAX_UPLOAD_BYTES + MULTIPART_MARGIN_BYTES

# Routes with a limit of their own. Each one checks who is asking before it reads the body, or
# receives a file (which goes to a temporary file, not to memory).
_ENDPOINT_MAX_BYTES: dict[str, int | None] = {
    'astrodex.upload_astrodex_image': FILE_MAX_BYTES,
    'observation_sessions.upload_observation_session_attachment': FILE_MAX_BYTES,
    'community.upload_own_avatar': FILE_MAX_BYTES,
    'instance.upload_instance_logo': FILE_MAX_BYTES,
    'connectors_myastroshine.integration_enhanced_api': FILE_MAX_BYTES,
    'observation_sessions.preview_fits_import': FITS_IMPORT_MAX_BYTES,
    'observation_sessions.apply_fits_import': FITS_IMPORT_MAX_BYTES,
    # No limit: the archive holds every picture of the instance, and only an admin may send one
    'admin.backup_restore_api': None,
}


def body_limit(endpoint: str | None, signed_in: bool) -> int | None:
    """The largest body, in bytes, the route accepts; None for no limit."""
    if endpoint in _ENDPOINT_MAX_BYTES:
        return _ENDPOINT_MAX_BYTES[endpoint]
    return DEFAULT_MAX_BYTES if signed_in else ANONYMOUS_MAX_BYTES


def refuse_large_body() -> tuple[Any, int] | None:
    """The 413 answer when the current request is larger than its route accepts, else None."""
    if not request.content_length and 'Transfer-Encoding' not in request.headers:
        return None  # no body at all, as for most requests: the session is not even looked at
    limit = body_limit(request.endpoint, 'user_id' in session)
    if limit is None:
        return None
    if (request.content_length or 0) > limit:
        logger.warning(f'Refused a {request.content_length}-byte {request.method} {request.path} (limit: {limit})')
        return jsonify({'error': 'request_too_large', 'max_bytes': limit}), 413
    request.max_content_length = limit
    return None
