"""Per-user data: erasing it, exporting it.

A user's data lives in two places:

- the database: the account row and the per-user records (Astrodex, observation log,
  wishlist, equipment, plans - see ``db/documents.py``). Deleting the account deletes them
  (``db/users_store.delete_user``);
- binary files named ``<user_id>_...`` (Astrodex pictures, session attachments, the
  profile avatar).
  ``user_data_dirs()`` is the single list of those directories, used both for the right
  to erasure (account deletion) and for the right to data portability (the "Download my
  data" ZIP).

Feature modules are imported lazily, inside the functions, so utils stays importable
without them (and without import cycles).
"""

import json
import os
import re
import tempfile
import zipfile
from datetime import UTC, datetime
from typing import IO, TYPE_CHECKING, Any

from utils.logging_config import get_logger
from utils.uploads import WORKING_SUFFIXES

if TYPE_CHECKING:
    from utils.auth import User

logger = get_logger(__name__)

_USER_ID_PATTERN = re.compile(r"^[A-Za-z0-9-]+$")
_SAFE_FILENAME_PATTERN = re.compile(r"^[a-zA-Z0-9_.-]+$")
_ACCOUNT_PREFIX = re.compile(r'([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})_', re.IGNORECASE)
# Already-compressed formats are stored as is in the ZIP
_STORED_EXTENSIONS = {'.jpg', '.jpeg', '.png', '.webp', '.gif', '.pdf', '.docx', '.zip'}

_EXPORT_README = """MyAstroBoard - personal data export

Exported on: {exported_at}
Account: {username} ({user_id})

account.json                     your account and profile (password and two-factor secrets excluded)
profile/                         your profile picture (avatar)
locations.json                   the observing locations available to you
astrodex/                        your Astrodex (objects, notes, picture metadata)
astrodex/images/                 your Astrodex pictures
equipment/                       your equipment profiles
observation_sessions/            your observation log
observation_sessions/attachments/  files attached to your sessions
plans/                           your Plan My Night plans
wishlist/                        your wishlist
imaging_projects/                your multi-night imaging projects (goals, saved framing)
fits_import/                     cameras and object names remembered by the FITS file import
myastrodisplay/                  your paired MyAstroDisplay screens (access tokens excluded)

Data files are JSON (UTF-8), readable by any text editor or program.
"""


def user_data_dirs() -> list[tuple[str, str]]:
    """``(archive folder, directory)`` for every directory holding ``<user_id>_...`` files.

    Resolved on each call (not at import) so tests that repoint a module's directory
    constant are honoured.
    """
    from observation import astrodex, observation_sessions
    from utils import user_identity

    return [
        ('astrodex/images', astrodex.ASTRODEX_IMAGES_DIR),
        ('observation_sessions/attachments', observation_sessions.attachments_dir()),
        ('profile', user_identity.AVATARS_DIR),
    ]


# Archive folder of each document folder in the export (json_layout uses the data-directory names)
_EXPORT_FOLDERS = {'equipments': 'equipment', 'projects': 'plans'}


def _user_documents(user_id: str) -> list[tuple[str, dict[str, Any]]]:
    """``(archive path, document)`` for every per-user document of ``user_id``."""
    from db import documents
    from db.json_layout import document_path

    exported: list[tuple[str, dict[str, Any]]] = []
    for kind, doc_key, data in documents.list_all_user_documents(user_id):
        try:
            path = document_path(kind, user_id, doc_key)
        except ValueError:
            logger.warning(f"Export: unknown document kind {kind!r} of {user_id}, skipped")
            continue
        if kind == 'myastrodisplay':
            # Lazy: utils/ must not depend on the connectors package at import time.
            from connectors.myastrodisplay_devices import export_document

            data = export_document(data)  # a token hash is a credential, never exported
        folder, filename = path.split('/', 1)
        exported.append((f"{_EXPORT_FOLDERS.get(folder, folder)}/{filename}", data))
    return exported


def is_valid_user_id(user_id: str) -> bool:
    """Whether ``user_id`` can start a file name: letters, digits and dashes only."""
    return bool(_USER_ID_PATTERN.fullmatch(user_id))


def file_account_id(filename: str) -> str | None:
    """The account a file name starts with, None for a name from before accounts had a UUID."""
    match = _ACCOUNT_PREFIX.match(filename)
    return match.group(1) if match else None


def _iter_user_files(user_id: str, include_working_files: bool):
    """Yield ``(archive folder, filename, absolute path)`` for each ``<user_id>_*`` file."""
    prefix = f"{user_id}_"
    for folder, directory in user_data_dirs():
        base_dir = os.path.realpath(directory)
        if not os.path.isdir(base_dir):
            continue
        for filename in sorted(os.listdir(base_dir)):
            if not filename.startswith(prefix):
                continue
            if not include_working_files and filename.endswith(WORKING_SUFFIXES):
                continue
            file_path = os.path.realpath(os.path.join(base_dir, filename))
            if file_path.startswith(base_dir + os.sep) and os.path.isfile(file_path):
                yield folder, filename, file_path


def purge_user_files(user_id: str) -> int:
    """Delete every per-user file of ``user_id`` (``<user_id>_*``) and return how many were removed.

    Only the binary files: the documents go with the account row (db/users_store.delete_user).

    Best effort: a file that cannot be removed is logged and skipped so one failure
    never leaves the rest of the user's data behind.
    """
    user_id = str(user_id)
    if not is_valid_user_id(user_id):
        logger.warning(f"Refusing to purge files for malformed user id {user_id!r}")
        return 0

    removed = 0
    for _folder, filename, file_path in list(_iter_user_files(user_id, include_working_files=True)):
        try:
            os.remove(file_path)
            removed += 1
        except OSError as remove_error:
            logger.warning(f"Failed to delete user data file {filename}: {remove_error}")
    return removed


def legacy_astrodex_pictures(user_id: str) -> list[tuple[str, str]]:
    """The user's own pictures without the ``<user_id>_`` prefix (older uploads)."""
    from observation import astrodex

    pictures: list[tuple[str, str]] = []
    try:
        data = astrodex.load_user_astrodex(user_id)
    except Exception as error:
        logger.warning(f"Could not read the astrodex of {user_id}: {error}")
        return pictures
    for item in data.get('items', []):
        for picture in item.get('pictures', []):
            filename = picture.get('filename') or ''
            if filename.startswith(f"{user_id}_") or not _SAFE_FILENAME_PATTERN.match(filename):
                continue
            file_path = astrodex.picture_file_path(user_id, filename)
            if file_path and os.path.isfile(file_path):
                pictures.append((filename, file_path))
    return pictures


def _account_record(user: User) -> dict[str, Any]:
    return {
        'user_id': user.user_id,
        'username': user.username,
        'role': user.role,
        'account_scope': user.account_scope,
        'created_at': user.created_at,
        'last_login': user.last_login,
        'two_factor_enabled': bool(user.totp_enabled),
        'push_subscriptions': len(user.push_subscriptions or []),
        'preferences': user.preferences,
        'profile': getattr(user, 'profile', None),
    }


def _locations_record(user: User) -> list[dict[str, Any]]:
    from utils.repo_config import get_locations_for_user, load_config

    try:
        return get_locations_for_user(load_config(), user)
    except Exception as error:
        logger.warning(f"Export: could not list locations of {user.username}: {error}")
        return []


def _write_json(archive: zipfile.ZipFile, name: str, payload: dict[str, Any] | list[Any]) -> None:
    archive.writestr(name, json.dumps(payload, indent=2, ensure_ascii=False), compress_type=zipfile.ZIP_DEFLATED)


def _compression_for(filename: str) -> int:
    return zipfile.ZIP_STORED if os.path.splitext(filename)[1].lower() in _STORED_EXTENSIONS else zipfile.ZIP_DEFLATED


def build_user_export(user: User) -> tuple[IO[bytes], str]:
    """Write a ZIP of everything stored about ``user``; return ``(file object at offset 0, download name)``.

    The archive goes to a temporary file rather than memory, since pictures can be
    large; the caller streams it and closing it deletes it.
    """
    if not is_valid_user_id(str(user.user_id)):
        raise ValueError('Invalid user id')

    exported_at = datetime.now(UTC)
    archive_file = tempfile.TemporaryFile()
    with zipfile.ZipFile(archive_file, mode='w') as archive:
        archive.writestr(
            'README.txt',
            _EXPORT_README.format(
                exported_at=exported_at.isoformat(timespec='seconds'), username=user.username, user_id=user.user_id
            ),
            compress_type=zipfile.ZIP_DEFLATED,
        )
        _write_json(archive, 'account.json', _account_record(user))
        _write_json(archive, 'locations.json', _locations_record(user))
        for archive_path, document in _user_documents(str(user.user_id)):
            _write_json(archive, archive_path, document)
        for folder, filename, file_path in _iter_user_files(str(user.user_id), include_working_files=False):
            archive.write(file_path, f"{folder}/{filename}", compress_type=_compression_for(filename))
        for filename, file_path in legacy_astrodex_pictures(str(user.user_id)):
            archive.write(file_path, f"astrodex/images/{filename}", compress_type=_compression_for(filename))

    archive_file.seek(0)
    safe_username = re.sub(r'[^A-Za-z0-9_.-]+', '_', user.username) or 'user'
    return archive_file, f"myastroboard_{safe_username}_data_{exported_at.strftime('%Y%m%d')}.zip"
