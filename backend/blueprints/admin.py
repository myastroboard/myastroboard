"""Admin operations Blueprint. Routes: /api/admin/*, /api/metrics, /api/config/export,
/api/backup/*, /api/logs/*
"""

import io
import json
import os
import time
import zipfile
from datetime import UTC, datetime
from typing import Any

from flask import Blueprint, Response, jsonify, request, send_file, session

from db import legacy_import
from skytonight import tns_client, transients
from utils import account_sessions, backup_archive, instance_identity, repo_config
from utils import app_settings as _app_settings
from utils.auth import admin_required, user_manager
from utils.constants import DATA_DIR, SKYTONIGHT_LOGS_DIR, SKYTONIGHT_SCHEDULER_STATUS_FILE
from utils.file_lock import interprocess_lock
from utils.image_privacy import strip_stored_pictures
from utils.ingress import browser_keeps_secure_cookies
from utils.logging_config import apply_log_retention, env_log_level, get_logger, refresh_log_levels
from utils.metrics_collector import collect_metrics
from utils.proxy_headers import forwarding_peer, normalize_proxy_addresses
from utils.security_settings import client_ip_is_trusted
from utils.user_data import user_data_dirs

logger = get_logger(__name__)

admin_bp = Blueprint('admin', __name__)


@admin_bp.route('/api/admin/app-settings', methods=['GET'])
@admin_required
def get_app_settings_api():
    """Return current persistent app settings (excludes secret key)."""
    settings = _app_settings.get_app_settings()
    log_level, console_log_level = _app_settings.get_log_levels()
    proxy_addresses = settings.get('proxy_addresses')
    proxy_address = forwarding_peer(request.environ)
    identity = instance_identity.get_identity()
    found = transients.current()
    return jsonify(
        {
            'vapid_contact_email': settings.get('vapid_contact_email', ''),
            'trust_proxy_headers': settings.get('trust_proxy_headers', False),
            'proxy_addresses': proxy_addresses,
            # The proxy this very request came through, for the page to suggest; None without one
            'proxy_address': proxy_address,
            'proxy_address_listed': client_ip_is_trusted(
                proxy_address, normalize_proxy_addresses(proxy_addresses) or []
            ),
            'session_cookie_secure': settings.get('session_cookie_secure', False),
            'search_engine_indexing': settings.get('search_engine_indexing', False),
            'external_base_url': _app_settings.get_external_base_url(),
            'privacy_notice_url': _app_settings.get_privacy_notice()['url'],
            'privacy_notice_text': _app_settings.get_privacy_notice()['text'],
            'privacy_notice_text_max_length': _app_settings.PRIVACY_NOTICE_TEXT_MAX_LENGTH,
            'instance_name': '' if identity.name == instance_identity.DEFAULT_NAME else identity.name,
            'instance_name_max_length': instance_identity.NAME_MAX_LENGTH,
            'instance_description': identity.description,
            'instance_description_max_length': instance_identity.DESCRIPTION_MAX_LENGTH,
            'instance_logo_path': identity.logo_path(),
            'public_pages_enabled': _app_settings.public_pages_enabled(),
            'tns_contact_name': tns_client.contact_name(),
            'tns_contact_name_max_length': tns_client.CONTACT_MAX_LENGTH,
            'transients': {key: found[key] for key in ('state', 'through', 'stale', 'failure')},
            'log_retention_days': _app_settings.get_log_retention_days(),
            'log_level': log_level,
            'console_log_level': console_log_level,
            # Set when an environment variable overrides the saved level
            'log_level_env': env_log_level('LOG_LEVEL'),
            'console_log_level_env': env_log_level('CONSOLE_LOG_LEVEL'),
        }
    )


_IDENTITY_ERRORS = {
    'settings.instance_name_too_long': 'The name of the instance is too long',
    'settings.instance_name_invalid': 'The name of the instance contains invalid characters',
    'settings.instance_description_too_long': 'The description of the instance is too long',
}
_TNS_NAME_ERRORS = {
    'settings.tns_name_too_long': 'The name is too long',
    'settings.tns_name_invalid': 'The name is not valid',
    'settings.tns_name_application': 'The name of the application is not accepted',
}


def _believed_proxies(settings: dict[str, Any]) -> Any:
    """Whose proxy headers these settings trust: False for nobody, else the addresses ([] = any)."""
    return bool(settings.get('trust_proxy_headers')) and (settings.get('proxy_addresses') or [])


@admin_bp.route('/api/admin/app-settings', methods=['POST'])
@admin_required
def update_app_settings_api():
    """Update persistent app settings. Returns requires_restart=True when proxy settings changed."""
    data = request.get_json(silent=True) or {}
    old_settings = _app_settings.get_app_settings()
    old_log_level, old_console_log_level = _app_settings.get_log_levels()

    external_base_url = _app_settings.normalize_external_base_url(
        data.get('external_base_url', old_settings.get('external_base_url', ''))
    )
    if external_base_url is None:
        return jsonify(
            {
                'error': 'external_base_url must be an http(s):// address',
                'error_key': 'settings.app_settings_external_base_url_invalid',
            }
        ), 400

    proxy_addresses = normalize_proxy_addresses(data.get('proxy_addresses', old_settings.get('proxy_addresses', [])))
    if proxy_addresses is None:
        return jsonify(
            {
                'error': 'proxy_addresses must be a list of IP addresses or CIDR networks',
                'error_key': 'settings.app_settings_proxy_addresses_invalid',
            }
        ), 400

    privacy_notice_url = _app_settings.normalize_privacy_notice_url(
        data.get('privacy_notice_url', old_settings.get('privacy_notice_url', ''))
    )
    if privacy_notice_url is None:
        return jsonify(
            {
                'error': 'privacy_notice_url must be an http(s):// address',
                'error_key': 'settings.privacy_notice_url_invalid',
            }
        ), 400
    privacy_notice_text = _app_settings.normalize_privacy_notice_text(
        data.get('privacy_notice_text', old_settings.get('privacy_notice_text', ''))
    )
    if privacy_notice_text is None:
        return jsonify(
            {
                'error': 'privacy_notice_text is too long',
                'error_key': 'settings.privacy_notice_text_too_long',
            }
        ), 400

    try:
        instance_name = instance_identity.normalize_name(
            data.get('instance_name', old_settings.get('instance_name', ''))
        )
        instance_description = instance_identity.normalize_description(
            data.get('instance_description', old_settings.get('instance_description', ''))
        )
    except instance_identity.IdentityError as error:
        return jsonify({'error': _IDENTITY_ERRORS[error.key], 'error_key': error.key}), 400

    try:
        tns_contact_name = tns_client.normalize_contact_name(
            data.get('tns_contact_name', _app_settings.get_tns_contact_name())
        )
    except tns_client.ContactNameError as error:
        # Only a name that was typed is refused: one from a restored backup must not block the other settings
        if 'tns_contact_name' in data:
            return jsonify({'error': _TNS_NAME_ERRORS[error.key], 'error_key': error.key}), 400
        tns_contact_name = ''

    # Turning on HTTPS-only cookies from a plain-HTTP page would lock the admin out: the browser
    # drops every Secure cookie the server sends to that page, so signing in (and out) stops
    # working there. Only the switch from off to on is refused; a value already on is kept.
    secure_requested = bool(data.get('session_cookie_secure', old_settings.get('session_cookie_secure', False)))
    if secure_requested and not old_settings.get('session_cookie_secure') and not browser_keeps_secure_cookies():
        logger.warning(
            f"Refused to turn on HTTPS-only session cookies from a plain-HTTP page ({request.host}), "
            f"requested by {session.get('username', '?')}"
        )
        return jsonify(
            {
                'error': 'Open this page over HTTPS before turning on HTTPS-only session cookies',
                'error_key': 'settings.app_settings_session_secure_needs_https',
            }
        ), 400

    public_pages_enabled = data.get('public_pages_enabled', old_settings.get('public_pages_enabled')) is True
    if (
        public_pages_enabled
        and not _app_settings.public_pages_enabled()
        and any(user.is_admin() and user.is_using_default_password() for user in user_manager.all_users())
    ):
        # A public address brings visitors to the sign-in page too
        return jsonify(
            {
                'error': 'Change the default administrator password before opening public pages',
                'error_key': 'settings.public_pages_default_password',
            }
        ), 400

    new_settings = {
        'vapid_contact_email': str(
            data.get('vapid_contact_email', old_settings.get('vapid_contact_email', ''))
        ).strip(),
        'trust_proxy_headers': bool(data.get('trust_proxy_headers', old_settings.get('trust_proxy_headers', False))),
        'proxy_addresses': proxy_addresses,
        'session_cookie_secure': secure_requested,
        'search_engine_indexing': bool(
            data.get('search_engine_indexing', old_settings.get('search_engine_indexing', False))
        ),
        'log_retention_days': _app_settings.normalize_log_retention_days(
            data.get('log_retention_days', old_settings.get('log_retention_days')),
            fallback=_app_settings.get_log_retention_days(),
        ),
        'log_level': _app_settings.normalize_log_level(data.get('log_level'), old_log_level),
        'console_log_level': _app_settings.normalize_log_level(data.get('console_log_level'), old_console_log_level),
        'external_base_url': external_base_url,
        'privacy_notice_url': privacy_notice_url,
        'privacy_notice_text': privacy_notice_text,
        'instance_name': instance_name,
        'instance_description': instance_description,
        # Changed by its own route only (blueprints/instance.py)
        'instance_logo': old_settings.get('instance_logo', ''),
        'public_pages_enabled': public_pages_enabled,
        'tns_contact_name': tns_contact_name,
    }

    _app_settings.save_app_settings(new_settings)
    if tns_contact_name != old_settings.get('tns_contact_name', ''):
        transients.contact_name_changed(tns_contact_name)

    # Log levels apply right away in this worker; the other workers follow within seconds
    refresh_log_levels(force=True)

    # A shorter retention applies right away rather than at the next daily pass
    if new_settings['log_retention_days'] != _app_settings.normalize_log_retention_days(
        old_settings.get('log_retention_days')
    ):
        apply_log_retention(new_settings['log_retention_days'])

    # Whose proxy headers are trusted requires a restart (applied to wsgi_app at startup); every other
    # setting, the HTTPS-only session cookie included, is read live by every worker
    requires_restart = _believed_proxies(new_settings) != _believed_proxies(old_settings)

    logger.info(
        f"App settings updated by {session.get('username', '?')}: "
        f"vapid_email={'set' if new_settings['vapid_contact_email'] else 'empty'}, "
        f"trust_proxy={new_settings['trust_proxy_headers']}, "
        f"proxy_addresses={new_settings['proxy_addresses'] or 'any'}, "
        f"session_secure={new_settings['session_cookie_secure']}, "
        f"search_engine_indexing={new_settings['search_engine_indexing']}, "
        f"external_base_url={new_settings['external_base_url'] or 'unset'}, "
        f"log_retention_days={new_settings['log_retention_days']}, "
        f"tns_contact={'set' if new_settings['tns_contact_name'] else 'empty'}, "
        f"log_level={new_settings['log_level']}, "
        f"console_log_level={new_settings['console_log_level']}"
    )
    return jsonify({'status': 'success', 'requires_restart': requires_restart})


@admin_bp.route('/api/admin/privacy/strip-picture-metadata', methods=['POST'])
@admin_required
def strip_picture_metadata_api():
    """Remove GPS and camera metadata from pictures stored before uploads were stripped (1.6.4).

    Body ``{"dry_run": true}`` counts without writing. Same as
    ``manage.py strip-picture-metadata``.
    """
    data = request.get_json(silent=True) or {}
    dry_run = data.get('dry_run') is True
    try:
        # A second request (another worker, a double click) waits for the first one to finish
        with interprocess_lock(os.path.join(DATA_DIR, 'picture_metadata.lock')):
            counts = strip_stored_pictures([directory for _folder, directory in user_data_dirs()], dry_run=dry_run)
    except Exception as error:
        logger.error(f'Picture metadata cleanup failed: {error}')
        return jsonify({'error': 'Internal server error'}), 500
    logger.info(
        f"Picture metadata cleanup{' (dry run)' if dry_run else ''} by {session.get('username', '?')}: {counts}"
    )
    return jsonify({'status': 'success', 'dry_run': dry_run, **counts})


@admin_bp.route('/api/admin/restart', methods=['POST'])
@admin_required
def restart_app_api():
    """Gracefully restart the container process. Docker restart policy handles the relaunch."""
    import signal as _signal
    import threading

    # Capture session data before leaving the request context - threads have no context.
    username = session.get('username', '?')

    def _deferred_restart():  # pragma: no cover - kills the process (PID 1 or this worker)
        time.sleep(1.5)
        logger.info(f"Container restart requested by {username} via admin UI")
        if os.path.exists('/.dockerenv'):
            # Inside Docker: kill PID 1 (gunicorn master / container entrypoint) so the
            # container exits and Docker's restart policy brings it back up.
            # Killing only the current worker PID would just cause gunicorn to replace it.
            os.kill(1, _signal.SIGTERM)
        else:
            # Local / non-Docker run: kill the current process directly.
            os.kill(os.getpid(), _signal.SIGTERM)

    threading.Thread(target=_deferred_restart, daemon=True).start()
    return jsonify({'status': 'restarting'})


@admin_bp.route('/api/metrics', methods=['GET'])
@admin_required
def get_system_metrics():
    """
    Get comprehensive system metrics including:
    - Container/VM detection with environment info
    - CPU, memory, swap, and disk information
    - Detailed disk space per folder with gauges
    - Environment process list with CPU/memory/uptime insights
    - Network statistics
    - Platform information
    """
    try:
        metrics = collect_metrics()
        return jsonify(metrics)
    except Exception:
        logger.error("Error getting system metrics")
        return jsonify({'error': 'Failed to retrieve system metrics'}), 500


@admin_bp.route('/api/config/export', methods=['GET'])
@admin_required
def export_config_api():
    """Download the stored configuration as config.json"""
    try:
        raw = repo_config.read_raw_config()
        if raw is None:
            return jsonify({"error": "Config file not found"}), 404

        payload = io.BytesIO(json.dumps(raw, indent=2, ensure_ascii=False).encode('utf-8'))
        return send_file(payload, mimetype="application/json", as_attachment=True, download_name="config.json")

    except Exception as e:
        logger.error(f"Error exporting config: {e}")
        return jsonify({'error': 'Internal server error'}), 500


def _backup_busy() -> tuple[Response, int]:
    logger.info('Backup or restore refused: another one is running')
    return jsonify({'error': 'A backup or a restore is already running, try again once it is done'}), 409


@admin_bp.route('/api/backup/download', methods=['GET'])
@admin_required
def backup_download_api():
    """
    Stream a ZIP archive of the user data: configuration, accounts, Astrodex (with pictures),
    equipment, observation log (with attachments) and wishlists, in the pre-1.7 JSON layout
    (see utils/backup_archive.py). Built in memory so no temporary file is left on disk. One
    backup or restore at a time: a request made meanwhile is answered 409.
    """
    try:
        buf = io.BytesIO()
        timestamp = datetime.now(UTC).strftime('%Y%m%d_%H%M%S')
        zip_filename = f"myastroboard_backup_{timestamp}.zip"
        with backup_archive.exclusive() as acquired:
            if not acquired:
                return _backup_busy()
            backup_archive.write_backup(buf)
        buf.seek(0)
        logger.info(f"Backup archive created: {zip_filename}")
        return send_file(buf, mimetype='application/zip', as_attachment=True, download_name=zip_filename)
    except Exception as e:
        logger.error(f"Error creating backup archive: {e}")
        return jsonify({'error': 'Internal server error'}), 500


@admin_bp.route('/api/backup/restore', methods=['POST'])
@admin_required
def backup_restore_api():
    """
    Restore user data from a backup ZIP produced by /api/backup/download (1.7, or 1.6 - same
    layout). Recognised entries: config.json, users.json, app_settings.json, astrodex/,
    equipments/, observation_sessions/, wishlist/. Unknown entries are silently ignored.

    Every recognised entry is parsed and validated before anything is written; the pictures are
    then unpacked next to the current ones and the database is written in one transaction. A folder
    present in the archive replaces that whole kind of data (stale documents or pictures from the
    previous state do not survive); users.json replaces the account list (accounts absent from it
    are deleted with their data and files). A restore that fails changes nothing.

    The answer names what the administrator should look at: ``accounts`` whose way in changed,
    ``screens_left_out``, ``pictures_not_cleaned``, ``proxy_trust_left_out`` and
    ``public_pages_closed``.

    No size cap is enforced on the archive: Astrodex portfolios containing many large
    astrophotography images can legitimately exceed hundreds of MB. It is read from the temporary
    file it was received in, one picture at a time. The endpoint is admin-only.
    """
    if 'file' not in request.files:
        return jsonify({'error': 'No file uploaded'}), 400

    upload = request.files['file']
    if not upload.filename or not upload.filename.lower().endswith('.zip'):
        return jsonify({'error': 'Uploaded file must be a .zip archive'}), 400

    try:
        if not zipfile.is_zipfile(upload.stream):
            return jsonify({'error': 'File is not a valid ZIP archive'}), 400
        upload.stream.seek(0)

        with backup_archive.exclusive() as acquired, zipfile.ZipFile(upload.stream, 'r') as archive:
            if not acquired:
                return _backup_busy()
            plan = backup_archive.plan_restore(archive)
            if plan.error:
                return jsonify({'error': plan.error}), 400
            if plan.empty:
                return (
                    jsonify(
                        {
                            'error': 'Archive contains no recognised backup entries '
                            '(expected config.json, users.json, app_settings.json, astrodex/, '
                            'equipments/ or observation_sessions/)'
                        }
                    ),
                    400,
                )
            report = backup_archive.apply_restore(archive, plan)
            if report.error:
                return jsonify({'error': report.error}), 400

        # Every session ended with the restore; this one goes on if the backup holds the same account
        account = user_manager.get_user_by_id(session['user_id'])
        session_version = account_sessions.session_version()
        if account and session_version is not None:
            account_sessions.keep_open(account.changed_from(session_version))

        if 'app_settings' in plan.settings or report.public_pages_closed:
            _app_settings.reload_app_settings()
            refresh_log_levels(force=True)

        logger.info(f"Backup restore completed: {report.restored} item(s) restored, {len(report.skipped)} skipped")
        return jsonify(
            {
                'status': 'success',
                'restored': report.restored,
                'skipped': len(report.skipped),
                'message': f'{report.restored} file(s) restored successfully',
                'accounts': report.accounts,
                'screens_left_out': report.screens_left_out,
                'pictures_not_cleaned': report.pictures_not_cleaned,
                'proxy_trust_left_out': report.proxy_trust_left_out,
                'public_pages_closed': report.public_pages_closed,
            }
        )

    except Exception as e:
        logger.error(f"Error restoring backup: {e}")
        return jsonify({'error': 'Internal server error'}), 500


@admin_bp.route('/api/admin/database/integrity-check', methods=['POST'])
@admin_required
def database_integrity_check_api():
    """Run SQLite's integrity and foreign key checks on demand (Metrics page)."""
    try:
        from db.health import integrity_check

        return jsonify(integrity_check())
    except Exception as e:
        logger.error(f"Error checking database integrity: {e}")
        return jsonify({'error': 'Internal server error'}), 500


@admin_bp.route('/api/admin/migration-backups', methods=['GET'])
@admin_required
def get_migration_backups_api():
    """What the 1.7 upgrade left in data/backups/ (archive of the 1.6 files, report, files set aside)."""
    try:
        return jsonify(legacy_import.migration_backups_summary())
    except Exception as e:
        logger.error(f"Error reading migration backups: {e}")
        return jsonify({'error': 'Internal server error'}), 500


@admin_bp.route('/api/admin/migration-backups/report', methods=['GET'])
@admin_required
def download_migration_report_api():
    """Download the newest import report as a text file."""
    try:
        path = legacy_import.latest_report_path()
        if path is None:
            return jsonify({'error': 'No import report'}), 404
        return send_file(path, mimetype='text/plain', as_attachment=True, download_name=os.path.basename(path))
    except Exception as e:
        logger.error(f"Error sending the import report: {e}")
        return jsonify({'error': 'Internal server error'}), 500


@admin_bp.route('/api/admin/migration-backups', methods=['DELETE'])
@admin_required
def delete_migration_backups_api():
    """Delete the 1.7 upgrade leftovers. Irreversible: the archive is the only way back to 1.6."""
    try:
        removed = legacy_import.delete_migration_backups()
        logger.info(f"Admin {session.get('username')} deleted the pre-1.7 migration backups")
        return jsonify({'status': 'success', 'removed': removed})
    except Exception as e:
        logger.error(f"Error deleting migration backups: {e}")
        return jsonify({'error': 'Internal server error'}), 500


@admin_bp.route('/api/logs/export', methods=['GET'])
@admin_required
def logs_export_api():
    """
    Create and stream a ZIP archive of log files:
      - data/myastroboard.log (and rotated variants *.log.1 … *.log.5)
      - data/skytonight/logs/ (full directory)
    Built in memory - no temporary file left on disk.
    """
    # Evolutive list: each entry is (source_path, archive_folder, is_dir)
    LOG_EXPORT_ENTRIES = [
        (os.path.join(DATA_DIR, 'myastroboard.log'), 'logs', False),
        (SKYTONIGHT_LOGS_DIR, 'skytonight/logs', True),
        (SKYTONIGHT_SCHEDULER_STATUS_FILE, 'skytonight/runtime', False),
    ]
    try:
        buf = io.BytesIO()
        timestamp = datetime.now(UTC).strftime('%Y%m%d_%H%M%S')
        zip_filename = f"myastroboard_logs_{timestamp}.zip"

        with zipfile.ZipFile(buf, mode='w', compression=zipfile.ZIP_DEFLATED) as zf:
            for source_path, arc_folder, is_dir in LOG_EXPORT_ENTRIES:
                if is_dir:
                    if os.path.isdir(source_path):
                        for root, _dirs, files in os.walk(source_path):
                            for fname in files:
                                full_path = os.path.join(root, fname)
                                rel = os.path.relpath(full_path, source_path)
                                zf.write(full_path, os.path.join(arc_folder, rel))
                else:
                    # Include rotated log files (e.g. myastroboard.log.1 … .5)
                    base_dir = os.path.dirname(source_path)
                    base_name = os.path.basename(source_path)
                    candidates = [source_path] + [os.path.join(base_dir, f"{base_name}.{i}") for i in range(1, 6)]
                    for candidate in candidates:
                        if os.path.isfile(candidate):
                            zf.write(candidate, os.path.join(arc_folder, os.path.basename(candidate)))

        buf.seek(0)
        logger.info(f"Log export archive created: {zip_filename}")
        return send_file(buf, mimetype='application/zip', as_attachment=True, download_name=zip_filename)
    except Exception as e:
        logger.error(f"Error creating log export archive: {e}")
        return jsonify({'error': 'Internal server error'}), 500


@admin_bp.route('/api/logs/level', methods=['GET'])
@admin_required
def get_log_level_api():
    """Return the active log levels of the log file and of the console"""
    from utils.logging_config import get_current_console_log_level, get_current_log_level

    refresh_log_levels()
    return jsonify({'level': get_current_log_level(), 'console_level': get_current_console_log_level()})


@admin_bp.route('/api/logs', methods=['GET'])
@admin_required
def get_logs_api():
    """Get application logs"""
    try:
        log_file = os.path.join(DATA_DIR, 'myastroboard.log')

        # Read log file if it exists
        if os.path.exists(log_file):
            with open(log_file, encoding='utf-8') as f:
                logs = f.readlines()

            # Get parameters
            limit = int(request.args.get('limit', 500))
            level = request.args.get('level', 'all').upper()
            offset = int(request.args.get('offset', 0))

            # Filter by level if specified
            if level != 'ALL':
                filtered_logs = []
                for log_line in logs:
                    if level in log_line:
                        filtered_logs.append(log_line.strip())
                logs = filtered_logs
            else:
                logs = [log.strip() for log in logs]

            # Apply pagination (limit=0 means return all)
            total_logs = len(logs)
            if limit <= 0:
                paginated_logs = logs
            else:
                start_idx = max(0, total_logs - limit - offset)
                end_idx = total_logs - offset
                paginated_logs = logs[start_idx:end_idx] if end_idx > start_idx else []

            return jsonify(
                {
                    "status": "success",
                    "logs": paginated_logs,
                    "total": total_logs,
                    "showing": len(paginated_logs),
                    "offset": offset,
                }
            )
        else:
            return jsonify(
                {
                    "status": "success",
                    "logs": [],
                    "total": 0,
                    "showing": 0,
                    "offset": 0,
                    "message": "No log file found yet",
                }
            )
    except Exception as e:
        logger.error(f"Error reading logs: {e}")
        return jsonify({'error': 'Internal server error'}), 500


@admin_bp.route("/api/logs/clear", methods=["POST"])
@admin_required
def clear_logs_api():
    """Clear application log file"""
    try:
        log_file = os.path.join(DATA_DIR, "myastroboard.log")

        # If the file exists, clear it - under the log handler's own lock so it
        # cannot interleave with a rotation done by another gunicorn worker
        with interprocess_lock(log_file + ".lock"):
            if os.path.exists(log_file):
                open(log_file, "w").close()

        return jsonify({"status": "success", "message": "Logs cleared"})

    except Exception as e:
        logger.error(f"Error clearing logs: {e}")
        return jsonify({'error': 'Internal server error'}), 500
