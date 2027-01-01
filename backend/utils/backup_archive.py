"""Admin backup ZIP: build it from the database, restore it into the database.

The archive keeps the pre-1.7 layout (see ``db/json_layout.py``), so a backup taken with
1.6 restores on 1.7 and an archive stays readable with any text editor:

    config.json  users.json  app_settings.json
    astrodex/<user_id>_astrodex.json            astrodex/images/...
    equipments/<user_id>_<type>.json
    observation_sessions/<user_id>_sessions.json  observation_sessions/attachments/...
    wishlist/<user_id>_wishlist.json
    imaging_projects/<user_id>_projects.json
    fits_import/<user_id>_mappings.json
    instance/...                                (the logo of the instance)

Deliberately absent, as before: plans (ephemeral), the security settings, the connector
secrets, the secret key and the VAPID keys (host-specific or secret), and the settings that say
what stands in front of the host (``app_settings.HOST_SETTINGS``).

A restore puts the data back, not what was withdrawn since: sessions stay ended, credentials an old
archive keeps in its configuration go to the secrets store, a disconnected screen stays
disconnected, public pages are off until the administrator turns them on again (one may have been
closed, or a picture withdrawn), and the accounts whose access changes are listed. When it fails,
the database and the files are what they were (``utils/backup_files.py`` for the files).

Feature modules are imported lazily, inside the functions (utils must stay importable
without them).
"""

import json
import os
import zipfile
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import IO, Any

from sqlalchemy import select

from db import documents, queries, schema, settings_store, users_store
from db.engine import data_dir, read, transaction
from db.json_layout import EQUIPMENT_TYPES, document_path, parse_document_path
from utils.account_sessions import account_without_sessions
from utils.app_settings import HOST_SETTINGS, get_app_settings
from utils.backup_files import (
    UNREADABLE_MEMBER_ERRORS,
    FileRestore,
    FilesNotRestoredError,
    clear_working_dirs,
    stored_files,
)
from utils.connector_secrets import has_legacy_secrets, migrate_all_legacy_secrets, without_address_credentials
from utils.file_lock import try_interprocess_lock
from utils.logging_config import get_logger
from utils.mqtt_connections import migrate_legacy_mqtt, normalize_legacy_mqtt
from utils.uploads import remove_quietly
from utils.user_data import file_account_id, is_valid_user_id, legacy_astrodex_pictures, purge_user_files

logger = get_logger(__name__)

# Settings shipped in the backup: archive name -> settings key
_SETTING_FILES = {'config.json': 'config', 'app_settings.json': 'app_settings'}
_USERS_FILE = 'users.json'
# Document kinds shipped in the backup, by archive folder (plans are not backed up)
_DOCUMENT_FOLDER_KINDS = {
    'astrodex': ('astrodex',),
    'equipments': tuple(f'equipment.{equipment_type}' for equipment_type in EQUIPMENT_TYPES),
    'observation_sessions': ('observation_sessions',),
    'wishlist': ('wishlist',),
    'myastrodisplay': ('myastrodisplay',),
    'imaging_projects': ('imaging_projects',),
    'fits_import': ('fits_mappings',),
    'instance': (),  # the logo only: its name is a setting
}
# The records are parsed in memory. Far more than an instance holds; the pictures are not counted.
MAX_RECORDS_BYTES = 256 * 1024 * 1024
_LOCK_FILE = 'backup_download.lock'


@contextmanager
def exclusive() -> Iterator[bool]:
    """Held while an archive is made or restored: False when another one already is."""
    with try_interprocess_lock(os.path.join(data_dir(), _LOCK_FILE)) as acquired:
        yield acquired


def _binary_dirs() -> dict[str, str]:
    """Archive folder -> directory of the binary files shipped in the backup."""
    from observation import astrodex, observation_sessions
    from utils import instance_identity

    return {
        'astrodex/images': astrodex.ASTRODEX_IMAGES_DIR,
        'observation_sessions/attachments': observation_sessions.attachments_dir(),
        'instance': instance_identity.INSTANCE_DIR,
    }


# --- Backup ------------------------------------------------------------------------------


def _json_bytes(value: Any) -> bytes:
    return json.dumps(value, indent=2, ensure_ascii=False).encode('utf-8')


def write_backup(target: IO[bytes]) -> int:
    """Write the backup ZIP to ``target``; return the number of archive members."""
    members = 0
    # A file dated before 1980 (a host without a clock) must not stop the backup: strict_timestamps
    with zipfile.ZipFile(target, mode='w', compression=zipfile.ZIP_DEFLATED, strict_timestamps=False) as archive:
        with read():
            for name, key in _SETTING_FILES.items():
                value = settings_store.get_setting(key)
                if key == 'app_settings' and isinstance(value, dict):
                    value = {name: setting for name, setting in value.items() if name not in HOST_SETTINGS}
                if value is not None:
                    archive.writestr(name, _json_bytes(value))
                    members += 1
            users = users_store.get_all_users()
            if users:
                archive.writestr(_USERS_FILE, _json_bytes(users))
                members += 1
            for kinds in _DOCUMENT_FOLDER_KINDS.values():
                for kind in kinds:
                    for user_id, doc_key, data in documents.list_documents(kind):
                        archive.writestr(document_path(kind, user_id, doc_key), _json_bytes(data))
                        members += 1
        for arc_folder, directory in _binary_dirs().items():
            for relative in stored_files(directory):
                try:
                    archive.write(os.path.join(directory, relative), f'{arc_folder}/{relative.replace(os.sep, "/")}')
                    members += 1
                except FileNotFoundError:
                    continue  # its owner deleted it meanwhile
    return members


# --- Restore -----------------------------------------------------------------------------


@dataclass
class RestorePlan:
    """What an archive contains, parsed and validated before anything is written."""

    settings: dict[str, Any] = field(default_factory=dict)
    users: dict[str, dict[str, Any]] | None = None
    # folder -> [(kind, user_id, doc_key, data)]
    documents: dict[str, list[tuple[str, str, str, dict[str, Any]]]] = field(default_factory=dict)
    # archive folder -> [(zip member, sanitized relative path)]
    binaries: dict[str, list[tuple[zipfile.ZipInfo, str]]] = field(default_factory=dict)
    # Why the archive cannot be restored (shown to the admin); nothing is written when set
    error: str | None = None

    @property
    def empty(self) -> bool:
        return not (self.settings or self.users is not None or self.documents or self.binaries)


@dataclass
class RestoreReport:
    restored: int = 0
    # Records and files of accounts that do not exist
    skipped: list[str] = field(default_factory=list)
    # Accounts that get back an access they no longer had: [{'username', 'changes': [...]}]
    accounts: list[dict[str, Any]] = field(default_factory=list)
    # MyAstroDisplay screens disconnected since the backup, which stay disconnected
    screens_left_out: int = 0
    pictures_not_cleaned: int = 0
    # The backup trusted the headers of a reverse proxy, this host does not: it still does not
    proxy_trust_left_out: bool = False
    # Members could open a page to the public: they no longer can until the administrator says so
    public_pages_closed: bool = False
    # Why nothing was restored (shown to the admin)
    error: str | None = None


# Returned by _load_json_member for a member that cannot be read or parsed
_UNREADABLE = object()


def _load_json_member(archive: zipfile.ZipFile, info: zipfile.ZipInfo) -> Any:
    try:
        with archive.open(info) as member:
            # With a size, so that no more is unpacked than the archive announces
            return json.loads(member.read(info.file_size + 1).decode('utf-8-sig'))
    except (*UNREADABLE_MEMBER_ERRORS, ValueError, RecursionError):
        return _UNREADABLE


def _member_error(info: zipfile.ZipInfo) -> str | None:
    """Why a member cannot be read. A backup is written with the usual compression, unprotected;
    the size of what the other methods unpack cannot be bounded."""
    if info.flag_bits & 0x1:
        return f'{info.filename} is protected by a password'
    if info.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
        return f'{info.filename} uses an unsupported compression'
    return None


def _users_error(users: Any) -> str | None:
    """Why the accounts of an archive cannot be restored."""
    from utils.auth import UserManager

    if users is _UNREADABLE:
        return 'users.json is not valid JSON - archive may be corrupt'
    is_valid, error = UserManager.validate_users_json_data(users)
    if not is_valid:
        return f'users.json is invalid: {error}'
    # The id of an account starts the name of its files
    if not all(is_valid_user_id(user_id) for user_id in users):
        return 'users.json is invalid: an account id may only hold letters, digits and dashes'
    return None


def _object_member_error(name: str, value: Any) -> str | None:
    if value is _UNREADABLE:
        return f'{name} is not valid JSON - archive may be corrupt'
    if not isinstance(value, dict):
        return f'{name} is not a JSON object - archive may be corrupt'
    return None


def _backed_up_document(name: str) -> tuple[str, str, str] | None:
    """``(kind, user_id, doc_key)`` for the record a member holds, None when it is none of a backup."""
    parsed = parse_document_path(name)
    # e.g. plans: never part of a backup
    return parsed if parsed and parsed[0] in _DOCUMENT_FOLDER_KINDS.get(name.split('/', 1)[0], ()) else None


def plan_restore(archive: zipfile.ZipFile) -> RestorePlan:
    """Parse and validate every recognised member (no write). Unknown members are ignored.

    An archive that cannot be restored comes back with ``error`` set (a message written
    here, never an exception's text, as it is shown to the admin).
    """
    from werkzeug.utils import secure_filename

    plan = RestorePlan()
    binary_folders = list(_binary_dirs())
    records_bytes = 0
    for info in archive.infolist():
        name = info.filename.replace('\\', '/').lstrip('/')
        if name.endswith('/'):
            continue
        folder = next((f for f in binary_folders if name.startswith(f + '/')), None)
        document = _backed_up_document(name)
        if folder is None and document is None and name not in _SETTING_FILES and name != _USERS_FILE:
            continue
        plan.error = _member_error(info)
        if plan.error:
            return plan
        if folder is not None:
            parts = [secure_filename(part) for part in name[len(folder) + 1 :].split('/') if part]
            if parts and all(parts):
                plan.binaries.setdefault(folder, []).append((info, os.path.join(*parts)))
            continue

        records_bytes += info.file_size
        if records_bytes > MAX_RECORDS_BYTES:
            plan.error = f'The records of this archive are larger than {MAX_RECORDS_BYTES // 1024**2} MB'
            return plan
        value = _load_json_member(archive, info)
        plan.error = _users_error(value) if name == _USERS_FILE else _object_member_error(name, value)
        if plan.error:
            return plan
        if name == _USERS_FILE:
            plan.users = value
        elif document is not None:
            plan.documents.setdefault(name.split('/', 1)[0], []).append((*document, value))
        else:
            plan.settings[_SETTING_FILES[name]] = value
    # A folder seen only through its binary files still replaces its documents (1.6 cleared
    # the whole directory): an archive with astrodex pictures but no astrodex JSON empties it.
    for folder in plan.binaries:
        plan.documents.setdefault(folder.split('/', 1)[0], [])
    return plan


def _restored_setting(key: str, value: dict[str, Any]) -> dict[str, Any]:
    """A setting of an archive as this instance stores it. Runs in the transaction of the restore."""
    if key == 'app_settings':
        current = settings_store.get_setting(key)
        kept = current if isinstance(current, dict) else {}
        value = {name: setting for name, setting in value.items() if name not in HOST_SETTINGS}
        return value | {name: kept[name] for name in HOST_SETTINGS if name in kept}

    # Before 1.6 the configuration held the credentials of the connectors, which move out as they do
    # when the application starts. One this instance already has wins.
    without_address_credentials(value)
    normalize_legacy_mqtt(value)
    migrate_all_legacy_secrets(value)
    migrate_legacy_mqtt(value)
    if has_legacy_secrets(value):
        raise RuntimeError('the connector credentials of the archive could not be stored')
    return value


def _close_public_pages() -> bool:
    """Turn public pages off; True when they were on. Runs in the transaction of the restore.

    A backup knows nothing of a page closed or a picture withdrawn since: with the switch left on, both
    would be on the Internet again at once. The choices of the members are kept.
    """
    settings = settings_store.get_setting('app_settings')
    if not isinstance(settings, dict) or settings.get('public_pages_enabled') is not True:
        return False
    settings_store.put_setting('app_settings', {**settings, 'public_pages_enabled': False})
    return True


def _two_factor(account: dict[str, Any]) -> str | None:
    return account.get('totp_secret') if account.get('totp_enabled') else None


def _accounts_to_check(before: dict[str, Any], restored: dict[str, Any]) -> list[dict[str, Any]]:
    """The accounts whose way in is not what it was before the restore, for the administrator."""
    from utils.auth import normalize_account_scope

    to_check = []
    for user_id, account in restored.items():
        previous = before.get(user_id)
        if previous is None:
            changes = ['returned']
        else:
            changes = [
                change
                for change, read_value in (
                    ('role', lambda record: record.get('role')),
                    ('password', lambda record: record.get('password_hash')),
                    ('two_factor', _two_factor),
                    ('networks', lambda record: normalize_account_scope(record.get('account_scope'))),
                )
                if read_value(previous) != read_value(account)
            ]
        if changes:
            to_check.append({'username': account['username'], 'changes': changes})
    return sorted(to_check, key=lambda account: str(account['username']).casefold())


def apply_restore(archive: zipfile.ZipFile, plan: RestorePlan) -> RestoreReport:
    """Write a validated plan: the files next to the ones in place, then the database in one
    transaction, and only then remove what the archive replaces.

    A failure leaves the instance as it was: ``error`` is set in the report for one the administrator
    can do something about, anything else is raised.
    """
    from connectors import myastrodisplay_devices

    report = RestoreReport()
    accounts = set(users_store.get_all_users() if plan.users is None else plan.users)
    binary_dirs = _binary_dirs()
    members: dict[str, list[tuple[zipfile.ZipInfo, str]]] = {}
    for folder, entries in plan.binaries.items():
        wanted = members.setdefault(os.path.abspath(binary_dirs[folder]), [])
        for info, relative in entries:
            owner = file_account_id(os.path.basename(relative))
            if owner is not None and owner not in accounts:
                report.skipped.append(f'{folder}/{relative}')
            else:
                wanted.append((info, relative))

    with FileRestore(members) as files:
        try:
            files.unpack(archive)
        except FilesNotRestoredError as failure:
            report.error = failure.reason
            return report
        with transaction() as conn:
            before = users_store.get_all_users()
            restored_users = before if plan.users is None else plan.users
            # On a new host every account is new, and every screen is still wanted
            same_instance = not before.keys().isdisjoint(restored_users)
            paired = myastrodisplay_devices.paired_tokens()
            removed = [user_id for user_id in before if user_id not in restored_users]
            # Files of the removed accounts that do not start with their id: only the records tell
            unnamed_files = {name: path for user_id in removed for name, path in legacy_astrodex_pictures(user_id)}

            for key, value in plan.settings.items():
                settings_store.put_setting(key, _restored_setting(key, value))
                report.restored += 1
            if plan.users is not None:
                for user_id in removed:
                    users_store.delete_user(user_id)
                users_store.upsert_users(account_without_sessions(record) for record in plan.users.values())
                report.restored += 1
            known_users = set(conn.execute(select(schema.users.c.user_id)).scalars())
            for folder, entries in plan.documents.items():
                for kind in _DOCUMENT_FOLDER_KINDS[folder]:
                    documents.delete_kind(kind)
                for kind, user_id, doc_key, data in entries:
                    if user_id not in known_users:
                        report.skipped.append(document_path(kind, user_id, doc_key))
                        continue
                    if kind == myastrodisplay_devices.DOCUMENT_KIND and same_instance:
                        data, left_out = myastrodisplay_devices.only_paired(data, paired.get(user_id, set()))
                        report.screens_left_out += left_out
                    documents.put_document(user_id, kind, data, doc_key)
                    report.restored += 1
            report.public_pages_closed = _close_public_pages()
            files.publish()
        files.remove_others()

    for user_id in removed:
        purge_user_files(user_id)
    for name, path in unnamed_files.items():
        if not queries.astrodex_picture_exists(name):
            remove_quietly(path)

    report.restored += files.restored
    report.pictures_not_cleaned = files.not_cleaned
    if same_instance:
        report.accounts = _accounts_to_check(before, restored_users)
    archived = plan.settings.get('app_settings', {})
    report.proxy_trust_left_out = bool(
        archived.get('trust_proxy_headers') and not get_app_settings()['trust_proxy_headers']
    )
    if report.skipped:
        logger.warning(f"Restore: skipped {len(report.skipped)} record(s) and file(s) of unknown accounts")
    return report


def clear_interrupted_restore() -> None:
    """Remove the working files of a restore that a stop of the application interrupted (at startup)."""
    with exclusive() as acquired:
        if acquired:
            clear_working_dirs(_binary_dirs().values())
