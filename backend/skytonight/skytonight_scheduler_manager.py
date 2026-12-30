"""
SkyTonight Scheduler Management
Handles the SkyTonight scheduler lifecycle, including creation, status, and refresh logic.
"""

import json
import os
import sys
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, Literal

from flask import Flask

from cache import cache_store
from skytonight.skytonight_calculator import load_calculation_results, run_calculations
from skytonight.skytonight_catalogue_builder import build_and_save_default_dataset
from skytonight.skytonight_storage import (
    drop_location_results,
    ensure_skytonight_directories,
)
from skytonight.skytonight_storage import (
    get_scheduler_lock_file as get_skytonight_scheduler_lock_file,
)
from skytonight.skytonight_storage import (
    get_scheduler_status_file as get_skytonight_scheduler_status_file,
)
from skytonight.skytonight_targets import invalidate_targets_dataset_cache
from utils import json_file_cache
from utils.constants import MAX_LOCATIONS, SKYTONIGHT_CALCULATION_LOG_FILE
from utils.logging_config import get_logger
from utils.repo_config import load_config

if TYPE_CHECKING:
    import threading

    from skytonight.skytonight_scheduler import SkyTonightScheduler

# Windows-compatible file locking
if sys.platform == 'win32':
    import msvcrt
else:  # pragma: no cover - import-time platform choice; the flock calls are tested
    import fcntl

logger = get_logger(__name__)


# ============================================================
# Log helpers
# ============================================================


def _append_skytonight_calculation_log(status: str, payload: dict[str, Any]) -> None:
    """Append a single line to the SkyTonight calculation log."""
    ensure_skytonight_directories()
    log_entry = {
        'timestamp': datetime.now(UTC).isoformat(),
        'status': status,
        'payload': payload,
    }
    try:
        with open(SKYTONIGHT_CALCULATION_LOG_FILE, 'a', encoding='utf-8') as file_obj:
            file_obj.write(json.dumps(log_entry, ensure_ascii=False) + '\n')
        _trim_calculation_log(SKYTONIGHT_CALCULATION_LOG_FILE, max_runs=5)
    except Exception as exc:
        logger.warning(f'Failed to append SkyTonight calculation log: {exc}')


def _trim_calculation_log(log_path: str, max_runs: int = 5) -> None:
    """Keep only the last *max_runs* runs in the calculation log.

    A run writes one dataset line plus one calculation line per scheduler
    location, so budget 1 + MAX_LOCATIONS lines per run.
    """
    try:
        with open(log_path, encoding='utf-8') as f:
            lines = [line for line in f.readlines() if line.strip()]
        max_lines = max_runs * (1 + MAX_LOCATIONS)
        if len(lines) > max_lines:
            with open(log_path, 'w', encoding='utf-8') as f:
                f.writelines(lines[-max_lines:])
    except Exception:
        pass  # log rotation is best-effort; failure must not abort the scheduler


# ============================================================
# Refresh pipeline
# ============================================================


def _release_shared_results() -> None:
    """Drop the in-memory targets dataset and the shared parsed results.

    The dataset build peaks at about 120 MB on top of what the process already holds; the
    previous dataset (about 50 MB) and a location's parsed DSO results (about 40 MB) are not
    needed meanwhile, and keeping them pushed a 512 MB host out of memory. Requests made during
    the run read the files again (one shared copy).
    """
    invalidate_targets_dataset_cache()
    json_file_cache.clear()


def _site_changed(computed: dict[str, Any], current: dict[str, Any] | None) -> bool:
    """True when the preset is gone, or no longer has the position it was computed for."""
    signature = cache_store.get_current_location_signature
    return signature(computed) != signature(current)


def _run_skytonight_refresh() -> dict[str, Any]:
    """Run the current SkyTonight refresh pipeline.

    Two phases:
    1. Rebuild the targets dataset (catalogue ingestion from PyOngc, MPC…) -
       shared by every location, built once.
    2. Run observability calculations for tonight once per scheduler location
       (install default + attributed/active presets), each writing its own
       per-location results cache.
    """
    ensure_skytonight_directories()
    config = load_config()
    comet_source_mode = str(
        config.get('skytonight', {}).get('datasets', {}).get('comets', {}).get('source') or 'mpc+jpl'
    )

    # --- Phase 1: catalogue dataset ---
    _release_shared_results()
    try:
        from skytonight.skytonight_calculator import _set_progress as _calc_set_progress

        _calc_set_progress('build_dataset')
    except Exception:
        pass  # progress reporting is optional - build proceeds regardless

    try:
        dataset_result = build_and_save_default_dataset(comet_source_mode=comet_source_mode)
        metadata = dataset_result.get('metadata', {}) if isinstance(dataset_result, dict) else {}
        dataset_counts = metadata.get('counts', {}) if isinstance(metadata, dict) else {}
        dataset_payload = {
            'dataset_generated': True,
            'generated_at': metadata.get('generated_at'),
            'sources': metadata.get('sources', []),
            'counts': dataset_counts,
        }
        _append_skytonight_calculation_log('dataset_success', dataset_payload)
    except Exception as exc:
        _append_skytonight_calculation_log('dataset_error', {'error': str(exc), 'comet_source_mode': comet_source_mode})
        raise

    # Again: run_calculations() must load the freshly built file, not a copy of the previous
    # one that a request reloaded during the build.
    _release_shared_results()

    # --- Phase 2: observability calculations, once per scheduler location ---
    from utils.repo_config import get_install_default_location, get_location_by_id, get_scheduler_locations

    locations = get_scheduler_locations(config)
    if not locations:
        locations = [get_install_default_location(config)]
    install_default_id = get_install_default_location(config).get('id')

    primary_result: dict[str, Any] = {}
    per_location_results: dict[str, Any] = {}
    for preset in locations:
        loc_id = preset.get('id')
        loc_name = preset.get('name') or loc_id
        try:
            calc_result = run_calculations(config=config, location=preset)
            _append_skytonight_calculation_log(
                'calculation_success',
                {**calc_result, 'location_id': loc_id, 'location_name': loc_name},
            )
        except Exception as exc:
            _append_skytonight_calculation_log(
                'calculation_error',
                {'error': str(exc), 'location_id': loc_id, 'location_name': loc_name},
            )
            # One location failing is not fatal - the dataset and the other
            # locations' results are still usable.
            logger.error(f'SkyTonight observability calculations failed for {loc_name}: {exc}')
            calc_result = {}
        if loc_id and _site_changed(preset, get_location_by_id(load_config(), loc_id)):
            # Moved or deleted by an administrator meanwhile: these results describe the
            # previous position. Without them, the next poll computes the new one.
            logger.info(f'Location preset {loc_id} changed during its calculation: results dropped')
            drop_location_results(loc_id)
            calc_result = {}
        if loc_id:
            per_location_results[loc_id] = calc_result
        if loc_id == install_default_id or not primary_result:
            primary_result = calc_result

    # 'calculation' keeps the install default's summary (existing UI contract);
    # 'calculations' details every location computed this run.
    return {**dataset_payload, 'calculation': primary_result, 'calculations': per_location_results}


# ============================================================
# Scheduler lifecycle
# ============================================================


def get_or_create_skytonight_scheduler(
    app: Flask, cache_ready_event: threading.Event | None = None
) -> SkyTonightScheduler | None:
    """Get the SkyTonight scheduler instance, creating it if necessary.

    *app* must be the Flask application instance (the real object, not a proxy).
    """
    if 'skytonight_scheduler' not in app.config:
        lock_file_path = get_skytonight_scheduler_lock_file()
        lock_file = None

        try:
            lock_file = open(lock_file_path, 'w')

            if sys.platform == 'win32':
                try:
                    msvcrt.locking(lock_file.fileno(), msvcrt.LK_NBLCK, 1)
                except OSError:
                    if not app.config.get('skytonight_scheduler_lock_logged'):
                        logger.debug(
                            'SkyTonight scheduler already running in another worker process, skipping creation'
                        )
                        app.config['skytonight_scheduler_lock_logged'] = True
                    app.config['is_skytonight_scheduler_worker'] = False
                    lock_file.close()
                    return None
            else:
                fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)

            logger.debug('Creating SkyTonight scheduler instance (acquired lock)...')
            from skytonight.skytonight_scheduler import SkyTonightScheduler

            scheduler = SkyTonightScheduler(
                config_loader=load_config,
                runner=_run_skytonight_refresh,
                app=app,
                cache_ready_event=cache_ready_event,
            )
            scheduler.start()
            app.config['skytonight_scheduler'] = scheduler
            app.config['skytonight_scheduler_lock_file'] = lock_file
            app.config['is_skytonight_scheduler_worker'] = True
            logger.debug('SkyTonight scheduler created and started successfully.')

        except OSError:
            if not app.config.get('skytonight_scheduler_lock_logged'):
                logger.debug('SkyTonight scheduler already running in another worker process, skipping creation')
                app.config['skytonight_scheduler_lock_logged'] = True
            app.config['is_skytonight_scheduler_worker'] = False
            if lock_file is not None:
                try:
                    lock_file.close()
                except Exception as close_err:
                    logger.debug('Failed to close lock file during cleanup: %s', close_err)
            return None
        except Exception as e:
            if lock_file is not None:
                try:
                    lock_file.close()
                except Exception as close_err:
                    logger.debug('Failed to close lock file during cleanup: %s', close_err)
            logger.error(f'Failed to create SkyTonight scheduler: {e}')
            app.config['is_skytonight_scheduler_worker'] = False
            return None

    return app.config.get('skytonight_scheduler')


def get_skytonight_scheduler_for_api() -> SkyTonightScheduler | Literal['remote_scheduler'] | None:
    """Get SkyTonight scheduler for API endpoints (call inside a request context)."""
    from flask import current_app

    # The scheduler keeps the app for its background thread, where the request-bound proxy no
    # longer resolves: hand it the real object. This path runs when the worker that owned the
    # scheduler died (OOM kill) and another worker takes the lock over.
    # current_app is a werkzeug LocalProxy at runtime; Flask types it as Flask
    scheduler = get_or_create_skytonight_scheduler(current_app._get_current_object())  # pyright: ignore[reportAttributeAccessIssue]
    if scheduler:
        return scheduler

    lock_file_path = get_skytonight_scheduler_lock_file()
    if os.path.exists(lock_file_path):
        test_file = None
        try:
            test_file = open(lock_file_path)
            if sys.platform == 'win32':
                try:
                    msvcrt.locking(test_file.fileno(), msvcrt.LK_NBLCK, 1)
                    return None
                except OSError:
                    return 'remote_scheduler'
            else:
                fcntl.flock(test_file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                return None
        except OSError:
            return 'remote_scheduler'
        finally:
            if test_file is not None:
                test_file.close()

    return None


def get_remote_skytonight_scheduler_status() -> dict[str, Any]:
    """Get SkyTonight scheduler status from shared file (used by remote workers)."""
    status_file = get_skytonight_scheduler_status_file()
    try:
        if os.path.exists(status_file):
            with open(status_file, encoding='utf-8') as file_obj:
                status = json.load(file_obj)
                if not isinstance(status.get('last_result'), dict):
                    status['last_result'] = {}

                # Backfill minimal last_result details when worker restarted and
                # persisted status lacks payload despite existing calculation cache.
                if not status['last_result']:
                    try:
                        calc_cache = load_calculation_results()
                        metadata = calc_cache.get('metadata', {}) if isinstance(calc_cache, dict) else {}
                        night_start = metadata.get('night_start')
                        night_end = metadata.get('night_end')
                        counts = metadata.get('counts', {}) if isinstance(metadata, dict) else {}
                        if night_start or night_end or counts:
                            status['last_result'] = {
                                'calculation': {
                                    'counts': {
                                        'deep_sky': counts.get('deep_sky', 0),
                                        'bodies': counts.get('bodies', 0),
                                        'comets': counts.get('comets', 0),
                                    },
                                    'night_start': night_start,
                                    'night_end': night_end,
                                    'night_found': bool(night_start and night_end),
                                }
                            }
                    except Exception:
                        pass  # stale or malformed results cache - leave last_result unset

                progress = status.get('progress')
                if not isinstance(progress, dict):
                    status['progress'] = {
                        'execution_duration_seconds': None,
                        'last_execution_duration_seconds': None,
                    }
                else:
                    progress.setdefault('execution_duration_seconds', None)
                    progress.setdefault('last_execution_duration_seconds', None)

                status['worker'] = 'remote'
                return status
    except Exception as e:
        logger.error(f'Failed to read remote SkyTonight scheduler status: {e}')

    from utils.repo_config import get_install_default_location

    config = load_config()
    return {
        'running': True,
        'enabled': bool(config.get('skytonight', {}).get('enabled', False)),
        'last_run': None,
        'next_run': None,
        'is_executing': False,
        'mode': 'remote',
        'reason': 'SkyTonight scheduler status unavailable from remote worker',
        'server_time_valid': False,
        'server_time': None,
        'timezone': str(get_install_default_location(config).get('timezone') or 'UTC'),
        'worker': 'remote',
        'last_error': None,
        'last_result': {},
        'progress': {
            'execution_duration_seconds': None,
        },
    }
