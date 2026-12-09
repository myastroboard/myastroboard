"""
MyAstroDisplay screens: pairing codes and per-user device records.

Two stores, both in the database so every gunicorn worker sees the same state:

- **Pending pairings** (the ``myastrodisplay_pairings`` setting). A screen calls
  ``start_pairing()`` and gets a 6-digit code to display plus a random pairing secret it keeps
  to itself. The user types the code in My settings (``confirm_pairing()``), which only
  records who claimed it. The screen then polls with its pairing secret (``poll_pairing()``):
  that call creates the device and hands its token over, once. The token is never stored in
  clear anywhere - only its SHA-256, on the device record - and nobody who merely knows the
  code (it is shown on a screen) can collect the token without the secret.
- **Devices** (one ``myastrodisplay`` document per user, ``{"devices": [...]}``). Per-user
  data: deleted with the account (``db.documents.delete_user_documents``), exported by
  "Download my data" without the token hashes (``export_document()``), shipped by the admin
  backup with them, so a restored instance keeps its screens paired.

Nothing here knows about HTTP; the routes are in blueprints/connectors_myastrodisplay.py.
"""

import hashlib
import secrets
import time
import uuid
from datetime import UTC, datetime
from typing import Any

from db import documents, settings_store
from db.engine import transaction
from utils.logging_config import get_logger

logger = get_logger(__name__)

DOCUMENT_KIND = 'myastrodisplay'
PAIRINGS_SETTING = 'myastrodisplay_pairings'

PAIRING_TTL_S = 600
# Pending pairings kept at once, all users together (a flood of pair/start gets refused past it)
MAX_PENDING_PAIRINGS = 50
TOKEN_PREFIX = 'mad_'

NAME_MAX_LEN = 40
FIRMWARE_MAX_LEN = 32
LOCATION_MODES = ('default', 'fixed', 'rotation')
ROTATION_MIN, ROTATION_MAX = 2, 4

# A screen's last_seen_at is rewritten at most this often (each write bumps the store revision)
_TOUCH_INTERVAL_S = 60


class PairingError(Exception):
    """A pairing step refused; ``code`` is the stable reason the API returns."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


def _hash(secret: str) -> str:
    return hashlib.sha256(secret.encode('utf-8')).hexdigest()


def _now_iso() -> str:
    return datetime.now(UTC).isoformat(timespec='seconds')


def clip_text(value: Any, limit: int) -> str:
    """A single-line string of at most ``limit`` characters ('' for anything not a string)."""
    if not isinstance(value, str):
        return ''
    return ' '.join(value.split())[:limit]


def normalize_code(code: Any) -> str | None:
    """The 6-digit code as typed (spaces and dashes ignored), or None when it cannot be one."""
    if not isinstance(code, str):
        return None
    digits = code.replace(' ', '').replace('-', '')
    return digits if len(digits) == 6 and digits.isdigit() else None


# --- Pending pairings ---------------------------------------------------------------------


def _live_pairings(current: Any, now: float) -> dict[str, dict[str, Any]]:
    """The stored pairings that have not expired yet."""
    if not isinstance(current, dict):
        return {}
    return {
        key: dict(value)
        for key, value in current.items()
        if isinstance(value, dict) and float(value.get('expires_at') or 0) > now
    }


def start_pairing(firmware: Any = None, hardware: Any = None, now: float | None = None) -> dict[str, Any]:
    """Open a pairing: ``{"code", "pairing_secret", "expires_in"}``.

    Raises PairingError('busy') when too many pairings are already pending.
    """
    now = time.time() if now is None else now
    secret = secrets.token_urlsafe(32)

    def _mutate(current: Any) -> tuple[dict[str, Any], str]:
        pairings = _live_pairings(current, now)
        if len(pairings) >= MAX_PENDING_PAIRINGS:
            raise PairingError('busy')
        used = {p.get('code') for p in pairings.values()}
        code = f'{secrets.randbelow(1_000_000):06d}'
        while code in used:
            code = f'{secrets.randbelow(1_000_000):06d}'
        pairings[_hash(secret)] = {
            'code': code,
            'created_at': now,
            'expires_at': now + PAIRING_TTL_S,
            'firmware': clip_text(firmware, FIRMWARE_MAX_LEN) or None,
            'hardware': clip_text(hardware, FIRMWARE_MAX_LEN) or None,
            'claimed_by': None,
            'name': None,
        }
        return pairings, code

    code = settings_store.modify_setting(PAIRINGS_SETTING, _mutate)
    logger.info("MyAstroDisplay: pairing opened")
    return {'code': code, 'pairing_secret': secret, 'expires_in': PAIRING_TTL_S}


def confirm_pairing(user_id: str, code: Any, name: Any, max_devices: int, now: float | None = None) -> None:
    """Claim the pending pairing showing ``code`` for ``user_id``.

    Raises PairingError: 'invalid_code' (unknown, expired or already claimed),
    'too_many_devices' (the user is at the admin's cap).
    """
    now = time.time() if now is None else now
    wanted = normalize_code(code)
    if wanted is None:
        raise PairingError('invalid_code')
    if len(list_devices(user_id)) >= max_devices:
        raise PairingError('too_many_devices')
    label = clip_text(name, NAME_MAX_LEN) or 'MyAstroDisplay'

    def _mutate(current: Any) -> tuple[dict[str, Any], bool]:
        pairings = _live_pairings(current, now)
        for pairing in pairings.values():
            if pairing.get('code') == wanted and not pairing.get('claimed_by'):
                pairing['claimed_by'] = user_id
                pairing['name'] = label
                return pairings, True
        return pairings, False

    if not settings_store.modify_setting(PAIRINGS_SETTING, _mutate):
        raise PairingError('invalid_code')
    logger.info(f"MyAstroDisplay: pairing code claimed by user {user_id}")


def poll_pairing(pairing_secret: Any, now: float | None = None) -> dict[str, Any]:
    """What a screen polling its pairing gets.

    ``{"status": "pending"}`` until the code is claimed; then, once,
    ``{"status": "paired", "token", "device": {...}}`` (the pairing is consumed and the device
    created in the same transaction); ``{"status": "expired"}`` for an unknown, expired or
    consumed pairing, or one claimed by a user who reached their cap or was deleted since.
    """
    now = time.time() if now is None else now
    if not isinstance(pairing_secret, str) or not pairing_secret:
        return {'status': 'expired'}
    key = _hash(pairing_secret)

    with transaction():
        pairings = _live_pairings(settings_store.get_setting(PAIRINGS_SETTING), now)
        pairing = pairings.get(key)
        if pairing is None:
            return {'status': 'expired'}
        user_id = pairing.get('claimed_by')
        if not user_id:
            return {'status': 'pending'}

        pairings.pop(key)
        settings_store.put_setting(PAIRINGS_SETTING, pairings)
        token = TOKEN_PREFIX + secrets.token_urlsafe(32)
        device = {
            'id': uuid.uuid4().hex[:12],
            'name': pairing.get('name') or 'MyAstroDisplay',
            'token_hash': _hash(token),
            'location_mode': 'default',
            'location_ids': [],
            'firmware': pairing.get('firmware'),
            'hardware': pairing.get('hardware'),
            'paired_at': _now_iso(),
            'last_seen_at': None,
        }
        document = documents.get_document(str(user_id), DOCUMENT_KIND) or {}
        devices = [d for d in (document.get('devices') or []) if isinstance(d, dict)]
        devices.append(device)
        try:
            documents.put_document(str(user_id), DOCUMENT_KIND, {**document, 'devices': devices})
        except Exception as exc:
            # The claiming account was deleted in between (foreign key): the pairing is dropped.
            logger.warning(f"MyAstroDisplay: could not store the device of user {user_id}: {exc}")
            return {'status': 'expired'}

    logger.info(f"MyAstroDisplay: device {device['id']} paired for user {user_id}")
    return {'status': 'paired', 'token': token, 'device': public_device(device)}


# --- Devices --------------------------------------------------------------------------------


def public_device(device: dict[str, Any]) -> dict[str, Any]:
    """A device record as the browser and the export may see it (no token hash)."""
    return {k: v for k, v in device.items() if k != 'token_hash'}


def export_document(data: dict[str, Any]) -> dict[str, Any]:
    """The user's document for "Download my data": every device, without its token hash."""
    devices = [public_device(d) for d in (data.get('devices') or []) if isinstance(d, dict)]
    return {**data, 'devices': devices}


def list_devices(user_id: str) -> list[dict[str, Any]]:
    """The user's devices, token hashes included (callers expose them through public_device)."""
    document = documents.get_document(user_id, DOCUMENT_KIND) or {}
    return [d for d in (document.get('devices') or []) if isinstance(d, dict)]


def list_all_devices() -> list[tuple[str, dict[str, Any]]]:
    """``(user_id, device)`` for every device of the instance."""
    result: list[tuple[str, dict[str, Any]]] = []
    for user_id, _key, document in documents.list_documents(DOCUMENT_KIND):
        result.extend((user_id, d) for d in (document.get('devices') or []) if isinstance(d, dict))
    return result


def _modify_device(user_id: str, device_id: str, change: Any) -> dict[str, Any] | None:
    """Apply ``change(device) -> device | None`` (None deletes it); the resulting device, or None."""
    with transaction():
        document = documents.get_document(user_id, DOCUMENT_KIND) or {}
        devices = [d for d in (document.get('devices') or []) if isinstance(d, dict)]
        for index, device in enumerate(devices):
            if device.get('id') != device_id:
                continue
            updated = change(dict(device))
            if updated is None:
                devices.pop(index)
            elif updated == device:
                return device
            else:
                devices[index] = updated
            documents.put_document(user_id, DOCUMENT_KIND, {**document, 'devices': devices})
            return updated if updated is not None else device
    return None


def validate_location_choice(mode: Any, location_ids: Any, allowed_ids: list[str]) -> tuple[str, list[str]] | None:
    """``(mode, ids)`` when the choice is valid for a user who can see ``allowed_ids``, else None."""
    if mode not in LOCATION_MODES:
        return None
    if mode == 'default':
        return 'default', []
    if not isinstance(location_ids, list) or not all(isinstance(i, str) for i in location_ids):
        return None
    ids = list(dict.fromkeys(location_ids))
    if any(i not in allowed_ids for i in ids):
        return None
    if mode == 'fixed' and len(ids) != 1:
        return None
    if mode == 'rotation' and not ROTATION_MIN <= len(ids) <= ROTATION_MAX:
        return None
    return mode, ids


def update_device(
    user_id: str, device_id: str, name: Any = None, location: tuple[str, list[str]] | None = None
) -> dict[str, Any] | None:
    """Rename a device and/or set its (already validated) location choice; None when unknown."""
    label = clip_text(name, NAME_MAX_LEN) if name is not None else None

    def _change(device: dict[str, Any]) -> dict[str, Any]:
        if label:
            device['name'] = label
        if location is not None:
            device['location_mode'], device['location_ids'] = location[0], list(location[1])
        return device

    return _modify_device(user_id, device_id, _change)


def revoke_device(user_id: str, device_id: str) -> bool:
    """Delete a device: its token stops working at once. False when it did not exist."""
    revoked = _modify_device(user_id, device_id, lambda _device: None) is not None
    if revoked:
        logger.info(f"MyAstroDisplay: device {device_id} of user {user_id} revoked")
    return revoked


def touch_device(user_id: str, device: dict[str, Any], firmware: Any = None, now: datetime | None = None) -> None:
    """Record that the screen just fetched its summary (throttled) and the firmware it reports."""
    now = now or datetime.now(UTC)
    version = clip_text(firmware, FIRMWARE_MAX_LEN) or None
    last_seen = device.get('last_seen_at')
    try:
        fresh = last_seen and (now - datetime.fromisoformat(last_seen)).total_seconds() < _TOUCH_INTERVAL_S
    except TypeError, ValueError:
        fresh = False
    if fresh and (version is None or version == device.get('firmware')):
        return

    def _change(current: dict[str, Any]) -> dict[str, Any]:
        current['last_seen_at'] = now.isoformat(timespec='seconds')
        if version:
            current['firmware'] = version
        return current

    try:
        _modify_device(user_id, str(device.get('id')), _change)
    except Exception as exc:
        logger.warning(f"MyAstroDisplay: could not record the visit of device {device.get('id')}: {exc}")


# --- Token lookup -------------------------------------------------------------------------


def authenticate(token: Any) -> tuple[str, dict[str, Any]] | None:
    """``(user_id, device)`` for a valid device token, None for anything else.

    Read from the database on every call, so a revocation made in any worker takes effect at
    the next request. No per-process index: a screen calls once per poll interval and an
    instance holds a handful of screens, while an index keyed by the store revision would go
    stale when a restore puts the counter back on a value it already had.
    """
    if not isinstance(token, str) or not token.startswith(TOKEN_PREFIX):
        return None
    wanted = _hash(token)
    for user_id, device in list_all_devices():
        if device.get('token_hash') == wanted:
            return user_id, device
    return None
