"""MyAstroShine integration - Astrodex <-> MyAstroShine image round-trip.

This module owns the server side of the "pull + webhook" handoff (see
docs/MYASTROSHINE.md):

- the browser opens MyAstroShine with a signed, single-use ``handoff`` token
  minted here (:func:`mint_handoff`);
- the MyAstroShine container calls back server-to-server, authenticated by that
  same token, to read the source picture (:func:`build_source_payload`) and to
  post the enhanced result (:func:`create_enhanced_duplicate`).

It is deliberately **not** a ``BaseConnector``: the feature is bidirectional,
lives in the Astrodex tab, and has its own routes. Its config is only stored
under ``config["connectors"]["myastroshine"]`` so it rides along in the backup
ZIP and stays consistent with the rest of the connector config.

Module boundaries: this imports :mod:`observation.astrodex` (same package) and
shared ``utils`` modules only - no new cross-feature import cycle.
"""

import base64
import hashlib
import hmac
import json
import os
import re
import time
import uuid
from datetime import UTC, datetime
from typing import Any

from connectors.myastroshine_connector import MyAstroShineConnector
from db import settings_store
from observation import astrodex
from utils import image_decode, uploads
from utils.auth import user_manager
from utils.connector_secrets import merge_secrets
from utils.image_privacy import strip_image_metadata
from utils.json_values import text_or_empty
from utils.logging_config import get_logger
from utils.repo_config import load_config

logger = get_logger(__name__)

# Handoff payload fields copied from the source picture onto the enhanced
# duplicate. Location and equipment are copied as a frozen snapshot (we do not
# re-resolve them from user input the way blueprints/astrodex.py does - this is
# a duplicate of an already-resolved picture, not a fresh upload).
_COPIED_PICTURE_FIELDS = (
    'date',
    'exposition_time',
    'frames',
    'integration_minutes',
    'iso',
    'device',
    'filters',
    'notes',
    'location_id',
    'location_name',
    'latitude',
    'longitude',
    'elevation',
    'combination_id',
    'combination_used_components',
    # A picture kept off the public page: so is what is made from it
    astrodex.PUBLIC_EXCLUDED_FIELD,
)

# Immutable provenance fields stamped on the enhanced duplicate. These are NOT
# in update_picture()'s allowed_fields - once set they never change (they are
# not edit-form fields).
ENHANCED_PICTURE_FIELDS = (
    'enhanced_by',
    'enhanced_at',
    'enhanced_from_picture_id',
    'enhanced_parameters',
    'enhanced_source_version',
)

# Handoffs this board issued and that are still valid (``settings`` table): jti -> what each one is
# for. MyAstroShine holds the key that signs them, so a signature does not say who made a handoff.
ISSUED_HANDOFFS_KEY = 'myastroshine_issued_handoffs'
_ISSUED_CLAIMS = ('user_id', 'item_id', 'picture_id', 'exp')
# Kept for each account; one more ends the oldest
MAX_HANDOFFS_PER_ACCOUNT = 50

# How MyAstroShine may sign a return, said to it in the handoff (claim ``sig``). Version 1 covers the
# payload and the image; version 2 covers the handoff too, so what was signed for one exchange is
# worth nothing in another. Version 1 is accepted until a return signed with version 2 arrives.
RETURN_SIGNATURE_VERSION = 2
# The ``kid`` whose returns are signed with version 2 (``settings`` table)
RETURN_SIGNATURE_KEY = 'myastroshine_return_signature'

# Consumed handoff jti store (``settings`` table, key below): jti -> expiry epoch seconds.
# One write transaction per check-and-mark, so a jti spent in one gunicorn worker is
# immediately spent for all of them.
CONSUMED_HANDOFFS_KEY = 'myastroshine_consumed_handoffs'


# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------


def get_integration_config(config: dict[str, Any] | None = None) -> dict[str, Any]:
    """Return the ``connectors.myastroshine`` config block, credentials included.

    The token and signing secret live in the connector-secrets sidecar (utils/connector_secrets.py),
    not in config.json; ``merge_secrets`` overlays them (and still honours a legacy value left in
    the config block on an install that has not been migrated yet).
    """
    if config is None:
        config = load_config()
    block = config.get('connectors', {}).get('myastroshine', {}) or {}
    return merge_secrets(MyAstroShineConnector.name, block, MyAstroShineConnector.SECRET_FIELDS)


def integration_enabled(cfg: dict[str, Any] | None = None) -> bool:
    """Effective-enabled: the switch is on AND url/token/signing_secret are all set."""
    if cfg is None:
        cfg = get_integration_config()
    return bool(cfg.get('enabled') and cfg.get('url') and cfg.get('token') and cfg.get('signing_secret'))


def _token_kid(token: str) -> str:
    """The key id shared with MyAstroShine: the first 12 chars of the token."""
    return (token or '')[:12]


# The user/item/picture ids carried by a handoff are all server-minted uuid4
# strings. They flow into per-user Astrodex file paths, so every entry point
# re-checks their shape before any disk access - defence in depth on top of the
# already-verified HMAC signature, and a CodeQL py/path-injection sanitizer
# barrier. Same lenient uuid-shape pattern the rest of the codebase uses
# (e.g. blueprints/tracking.py for launch ids).
_HANDOFF_ID_RE = re.compile(r'^[0-9a-f-]{36}$')


def _is_handoff_id(value: Any) -> bool:
    return isinstance(value, str) and _HANDOFF_ID_RE.match(value) is not None


# ---------------------------------------------------------------------------
# base64url helpers (no padding, matching the MyAstroShine contract)
# ---------------------------------------------------------------------------


def _b64url_encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b'=').decode('ascii')


def _b64url_decode(value: str) -> bytes:
    padding = '=' * (-len(value) % 4)
    return base64.urlsafe_b64decode(value + padding)


# ---------------------------------------------------------------------------
# Canonical JSON + webhook signature (must match
# app/services/astrodex_integration.py:canonical_json on the MyAstroShine side)
# ---------------------------------------------------------------------------


def canonical_json(payload: Any) -> str:
    """Deterministic JSON string used as HMAC signing input (sorted keys, no whitespace)."""
    return json.dumps(payload, separators=(',', ':'), sort_keys=True)


def _hmac_hex(secret: str, message: bytes) -> str:
    return hmac.new(secret.encode('utf-8'), message, hashlib.sha256).hexdigest()


def verify_return_signature(
    cfg: dict[str, Any], handoff: str, payload_obj: Any, image_bytes: bytes, signature_header: str
) -> bool:
    """Constant-time check of the ``X-Webhook-Signature`` on an inbound enhanced upload.

    The signing input is ``canonical_json(payload) + "\\n" + sha256_hex(image_bytes)`` (``sha256=<hex>``),
    preceded in version 2 (``v2=<hex>``) by ``"v2\\n" + sha256_hex(handoff) + "\\n"``: the image travels
    as its own multipart part, so its hash is bound into the signature rather than the (large) blob itself.
    """
    secret = cfg.get('signing_secret') or ''
    if not secret or not signature_header:
        return False
    signed = f"{canonical_json(payload_obj)}\n{hashlib.sha256(image_bytes).hexdigest()}"
    covers_handoff = signature_header.startswith('v2=')
    if covers_handoff:
        signed = f"v2\n{hashlib.sha256(handoff.encode('utf-8')).hexdigest()}\n{signed}"
    expected = f"{'v2' if covers_handoff else 'sha256'}={_hmac_hex(secret, signed.encode())}"
    if not hmac.compare_digest(expected.encode(), signature_header.encode('utf-8')):
        return False

    kid = _token_kid(cfg.get('token', ''))
    known = settings_store.get_setting(RETURN_SIGNATURE_KEY) == kid
    if covers_handoff and not known:
        settings_store.put_setting(RETURN_SIGNATURE_KEY, kid)
    elif known and not covers_handoff:
        logger.warning(
            "MyAstroShine return rejected: signed the former way, although this token already used the new one"
        )
        return False
    return True


# ---------------------------------------------------------------------------
# Handoff token
# ---------------------------------------------------------------------------


def mint_handoff(
    cfg: dict[str, Any], *, user_id: str, item_id: str, picture_id: str, callback_base: str
) -> dict[str, str]:
    """Mint an opaque, single-use handoff token for the browser to carry.

    ``callback_base`` is set by the board (never user input) - it is the URL the
    MyAstroShine container will call back. Returns ``{handoff, myastroshine_url,
    open_url}``. What the handoff is for is also kept here (``ISSUED_HANDOFFS_KEY``).
    """
    secret = cfg['signing_secret']
    now = int(time.time())
    payload = {
        'kid': _token_kid(cfg.get('token', '')),
        'callback_base': callback_base.rstrip('/'),
        'item_id': item_id,
        'picture_id': picture_id,
        'user_id': user_id,
        'iat': now,
        'exp': now + MyAstroShineConnector.HANDOFF_TTL_SECONDS,
        'jti': str(uuid.uuid4()),
        'sig': RETURN_SIGNATURE_VERSION,
    }
    _record_issued(payload)
    body = _b64url_encode(canonical_json(payload).encode('utf-8'))
    signature = _b64url_encode(hmac.new(secret.encode('utf-8'), body.encode('ascii'), hashlib.sha256).digest())
    token = f"{body}.{signature}"

    base_url = (cfg.get('url') or '').rstrip('/')
    return {
        'handoff': token,
        'myastroshine_url': base_url,
        'open_url': f"{base_url}/#/?handoff={token}",
    }


def _record_issued(claims: dict[str, Any]) -> None:
    """Remember what a new handoff is for, until it expires."""

    def _add(stored: Any) -> tuple[dict[str, dict[str, Any]], None]:
        now = time.time()
        issued = {
            jti: entry
            for jti, entry in (stored.items() if isinstance(stored, dict) else ())
            if isinstance(entry, dict) and entry.get('exp', 0) > now
        }
        own = sorted(
            (jti for jti, entry in issued.items() if entry.get('user_id') == claims['user_id']),
            key=lambda jti: issued[jti]['exp'],
        )
        for jti in own[: max(0, len(own) + 1 - MAX_HANDOFFS_PER_ACCOUNT)]:
            del issued[jti]
        issued[claims['jti']] = {name: claims[name] for name in _ISSUED_CLAIMS}
        return issued, None

    settings_store.modify_setting(ISSUED_HANDOFFS_KEY, _add)


def _was_issued(claims: dict[str, Any]) -> bool:
    """Whether this board made a handoff with these claims, for this account and this picture."""
    jti = claims.get('jti')
    issued = settings_store.get_setting(ISSUED_HANDOFFS_KEY)
    if not isinstance(jti, str) or not isinstance(issued, dict):
        return False
    return issued.get(jti) == {name: claims.get(name) for name in _ISSUED_CLAIMS}


def verify_handoff(cfg: dict[str, Any], token: str) -> dict[str, Any] | None:
    """Verify a handoff token's signature, ``kid`` and expiry, and that this board issued it.

    Returns its claims, or None.

    Does NOT check the single-use ``jti`` - read endpoints (``/source``,
    ``/source/image``) may be called repeatedly while the user edits. The
    consume check belongs to :func:`create_enhanced_duplicate`.
    """
    secret = cfg.get('signing_secret') or ''
    configured_token = cfg.get('token') or ''
    if not secret or not configured_token or not token or '.' not in token:
        return None

    body, _, signature = token.partition('.')
    expected_sig = _b64url_encode(hmac.new(secret.encode('utf-8'), body.encode('ascii'), hashlib.sha256).digest())
    if not hmac.compare_digest(signature, expected_sig):
        logger.warning("MyAstroShine handoff rejected: bad signature")
        return None

    try:
        claims = json.loads(_b64url_decode(body))
    except ValueError, json.JSONDecodeError:
        logger.warning("MyAstroShine handoff rejected: undecodable payload")
        return None

    if not isinstance(claims, dict):
        return None
    if claims.get('kid') != _token_kid(configured_token):
        logger.warning("MyAstroShine handoff rejected: kid mismatch (token rotated?)")
        return None
    try:
        expires = int(claims.get('exp', 0))
    except TypeError, ValueError:
        return None
    if time.time() >= expires:
        logger.info("MyAstroShine handoff rejected: expired")
        return None

    if not all(_is_handoff_id(claims.get(key)) for key in ('user_id', 'item_id', 'picture_id')):
        logger.warning("MyAstroShine handoff rejected: malformed identifiers")
        return None
    if not _was_issued(claims):
        logger.warning("MyAstroShine handoff rejected: not one this board issued")
        return None
    return claims


# ---------------------------------------------------------------------------
# Single-use jti tracking
# ---------------------------------------------------------------------------


def _unexpired(stored: Any, now: float) -> dict[str, float]:
    """The stored jtis that have not expired yet (malformed entries dropped)."""
    if not isinstance(stored, dict):
        return {}
    alive: dict[str, float] = {}
    for jti, expiry in stored.items():
        try:
            expiry_f = float(expiry)
        except TypeError, ValueError:
            continue
        if expiry_f > now:
            alive[str(jti)] = expiry_f
    return alive


def is_handoff_consumed(jti: str) -> bool:
    """Whether this handoff's jti has already been used to create a duplicate."""
    return jti in _unexpired(settings_store.get_setting(CONSUMED_HANDOFFS_KEY), time.time())


def mark_handoff_consumed(jti: str, expiry_epoch: float | None = None) -> None:
    """Record a handoff's jti as spent so a later replay is rejected with 409."""
    if expiry_epoch is None:
        expiry_epoch = time.time() + MyAstroShineConnector.HANDOFF_TTL_SECONDS

    def _mark(stored: dict[str, float] | None):
        alive = _unexpired(stored, time.time())
        alive[jti] = float(expiry_epoch)
        return alive, None

    settings_store.modify_setting(CONSUMED_HANDOFFS_KEY, _mark)


def claim_handoff(jti: str, expiry_epoch: float | None = None) -> bool:
    """Atomically mark a jti spent; False when it already was (in any worker).

    Check and mark happen in one write transaction, so two concurrent callbacks
    carrying the same handoff cannot both get through.
    """
    if expiry_epoch is None:
        expiry_epoch = time.time() + MyAstroShineConnector.HANDOFF_TTL_SECONDS

    def _claim(stored: dict[str, float] | list[str] | None):
        alive = _unexpired(stored, time.time())
        if jti in alive:
            return None, False
        alive[jti] = float(expiry_epoch)
        return alive, True

    return settings_store.modify_setting(CONSUMED_HANDOFFS_KEY, _claim)


def release_handoff(jti: str) -> None:
    """Un-spend a claimed jti after the duplicate could not be created, so it can be retried."""

    def _release(stored: Any) -> tuple[dict[str, float], None]:
        alive = _unexpired(stored, time.time())
        alive.pop(jti, None)
        return alive, None

    settings_store.modify_setting(CONSUMED_HANDOFFS_KEY, _release)


# ---------------------------------------------------------------------------
# Source picture payload (board -> MyAstroShine)
# ---------------------------------------------------------------------------


def _find_item_and_picture(
    user_id: str, item_id: str, picture_id: str
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    # user_id builds a per-user file path inside load_user_astrodex(); re-check
    # its shape here, right before that call, regardless of upstream validation.
    if not _is_handoff_id(user_id):
        return None, None
    data = astrodex.load_user_astrodex(user_id)
    for item in data.get('items', []):
        if item.get('id') != item_id:
            continue
        for picture in item.get('pictures', []):
            if picture.get('id') == picture_id:
                return item, picture
        return item, None
    return None, None


def build_source_payload(claims: dict[str, Any], token: str = '') -> dict[str, Any] | None:
    """Build the source-picture metadata payload MyAstroShine loads into an edit session.

    ``token`` is the raw handoff string; it is echoed back into ``image.url`` so
    MyAstroShine can fetch the bytes without reassembling the query itself.
    The payload says what the picture is and how it was taken, never where nor the owner's
    notes: the enhanced duplicate gets those from the source picture, on this side.
    Returns None when the item or picture named in the handoff no longer exists.
    """
    user_id = claims.get('user_id', '')
    item_id = claims.get('item_id', '')
    picture_id = claims.get('picture_id', '')
    item, picture = _find_item_and_picture(user_id, item_id, picture_id)
    if not item or not picture:
        return None

    filename = picture.get('filename') or ''
    _, ext = os.path.splitext(filename)
    content_type = {
        '.jpg': 'image/jpeg',
        '.jpeg': 'image/jpeg',
        '.png': 'image/png',
        '.gif': 'image/gif',
        '.webp': 'image/webp',
    }.get(ext.lower(), 'application/octet-stream')

    return {
        'object': {
            'item_id': item_id,
            'name': item.get('name', ''),
            'type': item.get('type', ''),
            'catalogue': item.get('catalogue', ''),
            'constellation': item.get('constellation', ''),
        },
        'picture': {
            'source_picture_id': picture_id,
            'date': picture.get('date', ''),
            'exposition_time': picture.get('exposition_time'),
            'frames': picture.get('frames'),
            'integration_minutes': picture.get('integration_minutes'),
            'iso': picture.get('iso', ''),
            'device': picture.get('device', ''),
            'filters': picture.get('filters', ''),
            'combination_id': picture.get('combination_id'),
            'combination_used_components': picture.get('combination_used_components'),
            'rating': picture.get('rating'),
        },
        'image': {
            'url': (
                f"/api/astrodex/integration/source/image?handoff={token}"
                if token
                else '/api/astrodex/integration/source/image'
            ),
            'filename': filename,
            'content_type': content_type,
        },
    }


def resolve_source_image_path(claims: dict[str, Any]) -> str | None:
    """Resolve the source picture's image to an absolute path inside the images dir.

    Returns None when the picture is gone, or when its file is missing or is not a file
    of the handoff's user (astrodex.picture_file_path).
    """
    user_id = claims.get('user_id', '')
    _, picture = _find_item_and_picture(user_id, claims.get('item_id', ''), claims.get('picture_id', ''))
    if not picture:
        return None
    file_path = astrodex.picture_file_path(user_id, picture.get('filename'))
    return file_path if file_path and os.path.isfile(file_path) else None


# ---------------------------------------------------------------------------
# Enhanced duplicate (MyAstroShine -> board)
# ---------------------------------------------------------------------------


def _now_iso() -> str:
    return datetime.now(UTC).isoformat()


def _save_enhanced_image(user_id: str, image_bytes: bytes) -> str | None:
    """Write the enhanced JPEG under data/astrodex/images/ and return its filename.

    Mirrors upload_astrodex_image()'s ``<user_id>_<uuid>.<ext>`` naming and
    realpath containment barrier. MyAstroShine renders JPEG. Metadata is stripped like
    a direct upload; a body that is not a parseable image is kept as sent, since it
    comes from the signed peer rather than a browser. A picture the server could never
    show is refused.
    """
    if not _is_handoff_id(user_id):
        return None
    try:
        image_decode.check_picture(image_bytes)
    except image_decode.PictureTooLargeError as error:
        raise EnhancedDuplicateError(413, 'the enhanced picture is too large') from error
    except ValueError:
        pass  # not a picture this server knows: see below
    try:
        image_bytes = strip_image_metadata(image_bytes)
    except ValueError as error:
        logger.warning("MyAstroShine enhanced image kept unstripped (not a parseable image): %s", error)
    astrodex.ensure_astrodex_directories()
    filename = f"{user_id}_{uuid.uuid4()}.jpg"
    base_dir = os.path.realpath(astrodex.ASTRODEX_IMAGES_DIR)
    file_path = os.path.realpath(os.path.join(base_dir, filename))
    if not file_path.startswith(base_dir + os.sep):
        logger.warning("MyAstroShine enhanced image path escaped images dir")
        return None
    with uploads.complete_file(file_path) as handle:
        handle.write(image_bytes)
    return filename


class EnhancedDuplicateError(Exception):
    """Raised when the enhanced duplicate cannot be created. ``status`` is the HTTP code."""

    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status
        self.message = message


def create_enhanced_duplicate(claims: dict[str, Any], image_bytes: bytes, payload: dict[str, Any]) -> dict[str, Any]:
    """Create a duplicated Astrodex picture on the same item, carrying the enhanced image.

    Never replaces the source: a new picture is appended. Copies the source
    picture's frozen metadata snapshot, stamps the ``enhanced_*`` provenance
    fields, and marks the handoff jti spent.

    Raises :class:`EnhancedDuplicateError` (with an HTTP ``status``) on any
    failure; returns ``{"status": "created", "item_id", "picture_id"}`` on success.
    """
    jti = claims.get('jti', '')
    # Claim before doing any work so a concurrent replay (possibly on another
    # gunicorn worker) is rejected; un-claim on failure so the handoff can be retried.
    if not jti or not claim_handoff(jti, claims.get('exp')):
        raise EnhancedDuplicateError(409, 'handoff already consumed')
    try:
        return _create_enhanced_duplicate_claimed(claims, image_bytes, payload)
    except BaseException:
        release_handoff(jti)
        raise


def _create_enhanced_duplicate_claimed(
    claims: dict[str, Any], image_bytes: bytes, payload: dict[str, Any]
) -> dict[str, Any]:
    user_id = claims.get('user_id', '')
    item_id = claims.get('item_id', '')
    source_picture_id = claims.get('picture_id', '')

    # Re-validate the ids that build Astrodex file paths (user_id / item_id),
    # right before they are handed to observation.astrodex, independent of
    # verify_handoff() - see _HANDOFF_ID_RE.
    if not (_is_handoff_id(user_id) and _is_handoff_id(item_id) and _is_handoff_id(source_picture_id)):
        raise EnhancedDuplicateError(401, 'malformed handoff identifiers')

    # The handoff outlives the request that made it: the account decides again whether it may write
    account = user_manager.get_user_by_id(user_id)
    if account is None or not account.can_write():
        raise EnhancedDuplicateError(403, 'this account cannot add pictures')

    item, source = _find_item_and_picture(user_id, item_id, source_picture_id)
    if not item or not source:
        raise EnhancedDuplicateError(404, 'source item or picture no longer exists')

    cfg = get_integration_config()
    parameters = payload.get('parameters') if isinstance(payload.get('parameters'), dict) else {}

    new_picture_data: dict[str, Any] = {field: source.get(field) for field in _COPIED_PICTURE_FIELDS}
    new_picture_data['rating'] = source.get('rating') if cfg.get('copy_rating') else None
    new_picture_data['enhanced_by'] = 'myastroshine'
    new_picture_data['enhanced_at'] = _now_iso()
    new_picture_data['enhanced_from_picture_id'] = source_picture_id
    new_picture_data['enhanced_parameters'] = parameters
    new_picture_data['enhanced_source_version'] = text_or_empty(payload.get('myastroshine_version'), 40) or None

    note = payload.get('note')
    if isinstance(note, str) and note.strip():
        base_notes = new_picture_data.get('notes') or ''
        new_picture_data['notes'] = f"{base_notes}\n{note.strip()}".strip() if base_notes else note.strip()

    filename = _save_enhanced_image(user_id, image_bytes)
    if not filename:
        raise EnhancedDuplicateError(500, 'could not store enhanced image')
    new_picture_data['filename'] = filename

    new_picture = astrodex.add_picture_to_item(user_id, item_id, new_picture_data)
    if not new_picture:
        raise EnhancedDuplicateError(404, 'item disappeared while saving')

    logger.info(
        "MyAstroShine: created enhanced duplicate picture %s on item %s for user %s",
        new_picture.get('id'),
        item_id,
        user_id,
    )
    return {'status': 'created', 'item_id': item_id, 'picture_id': new_picture.get('id')}
