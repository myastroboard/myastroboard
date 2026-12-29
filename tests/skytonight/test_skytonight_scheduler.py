"""Tests for SkyTonight scheduler schedule resolution."""

import os
import threading
import time
from contextlib import contextmanager
from datetime import datetime, timedelta
from types import SimpleNamespace as NS
from unittest.mock import patch
from zoneinfo import ZoneInfo

import pytest

from skytonight.skytonight_scheduler import (
    SkyTonightSchedule,
    SkyTonightScheduler,
    _is_server_time_valid,
    _parse_local_datetime,
    resolve_schedule,
)


def _base_config():
    return {
        'location': {
            'name': 'Paris',
            'latitude': 48.866669,
            'longitude': 2.33333,
            'elevation': 35,
            'timezone': 'Europe/Paris',
        },
        'skytonight': {'enabled': True},
    }


def test_resolve_schedule_uses_fallback_for_invalid_time():
    config = _base_config()
    now = datetime(2020, 1, 1, 12, 0, tzinfo=ZoneInfo('Europe/Paris'))
    schedule = resolve_schedule(config, now=now)

    assert schedule.server_time_valid is False
    assert schedule.mode == 'fallback-6h'
    assert schedule.next_run is not None


def test_resolve_schedule_prefers_soonest_valid_candidate():
    config = _base_config()
    # Fixed date for deterministic behavior across runs/environments.
    # April 1 at 04:00 Paris time gives a proper nautical night; pick the next upcoming one.
    now = datetime(2026, 4, 1, 4, 0, tzinfo=ZoneInfo('Europe/Paris'))
    schedule = resolve_schedule(config, now=now)

    assert schedule.server_time_valid is True
    assert schedule.next_run is not None
    assert schedule.next_run > now
    assert schedule.mode in {'post-nautical-night', 'pre-nautical-night'}


def test_resolve_schedule_keeps_timezone_from_config():
    config = _base_config()
    now = datetime(2026, 4, 1, 22, 0, tzinfo=ZoneInfo('Europe/Paris'))
    schedule = resolve_schedule(config, now=now)

    assert schedule.timezone == 'Europe/Paris'


def test_resolve_schedule_post_night_candidate_is_after_dawn():
    """At 06:05, resolve_schedule should offer a post-night slot after nautical dawn.

    This demonstrates why a committed_next_run is required: the freshly-computed
    next_run is always in the future, so comparing server_time against it would
    never fire - we must track the previously committed time.
    """
    config = _base_config()
    just_past_six = datetime(2026, 4, 3, 6, 5, tzinfo=ZoneInfo('Europe/Paris'))
    schedule = resolve_schedule(config, now=just_past_six)

    assert schedule.next_run is not None
    assert schedule.next_run > just_past_six
    assert schedule.mode in {'post-nautical-night', 'pre-nautical-night'}


def test_disabled_scheduler_does_not_execute_runner(monkeypatch):
    stored_status = {}
    calls = []

    def _save_status(payload):
        stored_status.clear()
        stored_status.update(payload)
        return True

    def _load_status(default=None):
        if stored_status:
            return dict(stored_status)
        if default is not None:
            return dict(default)
        return {}

    monkeypatch.setattr('skytonight.skytonight_scheduler.save_scheduler_status', _save_status)
    monkeypatch.setattr('skytonight.skytonight_scheduler.load_scheduler_status', _load_status)

    scheduler = SkyTonightScheduler(
        config_loader=lambda: {
            'location': {
                'name': 'Paris',
                'latitude': 48.866669,
                'longitude': 2.33333,
                'timezone': 'Europe/Paris',
            },
            'skytonight': {'enabled': False},
        },
        runner=lambda: calls.append('ran'),
    )

    scheduler._execute_cycle()
    status = scheduler.get_status()

    assert calls == []
    assert status['enabled'] is False
    assert status['mode'] == 'disabled'
    assert status['next_run'] is None


def test_missed_run_recovery_on_startup(monkeypatch):
    """Missed-run recovery: if the app restarts after triggering a run (status
    already shows tonight's next_run) but before the run completed (last_run
    not updated), the startup block should restore the missed post-night slot
    so the loop fires on the first iteration.

    Scenario mirrors the real incident:
      - last_run  = 2026-04-03 23:14 (previous night's run)
      - last_result.calculation.night_end = 2026-04-04T05:20:00+02:00
        → expected post-night slot = night_end + 1h = 06:20 April 4
      - persisted next_run = 2026-04-04 21:05 (tonight's pre-night, already
        advanced when the morning run was triggered mid-execution)
      - server restarts at current time (past 06:20)
      - expected: _committed_next_run is restored to 06:20 so the loop check
        (server_time >= committed) fires immediately.
    """
    # The missed slot is 30 seconds in the past so the recovery check fires.
    base_now = datetime.now(ZoneInfo('Europe/Paris'))
    past_slot = base_now - timedelta(seconds=30)
    night_end = past_slot - timedelta(hours=1)  # night_end = missed_slot - 1h
    # next_run in the status is 4 hours in the future (well past the missed slot)
    future_next_run = base_now + timedelta(hours=4)
    last_run = past_slot - timedelta(hours=6)  # comfortably before the missed slot

    stored_status = {
        'last_run': last_run.isoformat(),
        'next_run': future_next_run.isoformat(),
        'last_result': {
            'calculation': {
                'night_end': night_end.isoformat(),
            }
        },
    }
    run_calls = []

    def _save_status(payload):
        stored_status.clear()
        stored_status.update(payload)

    def _load_status(default=None):
        return dict(stored_status) if stored_status else (default or {})

    def _has_results(*_a, **_k):
        return True  # pretend previous results exist (no forced re-run)

    def _ensure_dirs():
        pass

    def _trigger_file():
        return '/tmp/nonexistent_trigger_skytonight'

    monkeypatch.setattr('skytonight.skytonight_scheduler.save_scheduler_status', _save_status)
    monkeypatch.setattr('skytonight.skytonight_scheduler.load_scheduler_status', _load_status)
    monkeypatch.setattr('skytonight.skytonight_scheduler.has_calculation_results', _has_results)
    monkeypatch.setattr('skytonight.skytonight_scheduler.ensure_skytonight_directories', _ensure_dirs)
    monkeypatch.setattr('skytonight.skytonight_scheduler.get_scheduler_trigger_file', _trigger_file)
    monkeypatch.setattr('skytonight.skytonight_scheduler.append_scheduler_log', lambda msg: None)
    # Keep this test deterministic and fast: recovery is about restoring
    # _committed_next_run from persisted status, not about real solar calculations.
    monkeypatch.setattr(
        'skytonight.skytonight_scheduler.resolve_schedule',
        lambda _config: SkyTonightSchedule(
            mode='post-nautical-night',
            next_run=future_next_run,
            server_time_valid=True,
            reason='test-schedule',
            server_time=base_now,
            timezone='Europe/Paris',
        ),
    )

    stop_event = threading.Event()

    def runner():
        run_calls.append('ran')
        stop_event.set()
        return {'dataset_generated': True}

    scheduler = SkyTonightScheduler(
        config_loader=lambda: {
            'location': {
                'name': 'Paris',
                'latitude': 48.866669,
                'longitude': 2.33333,
                'timezone': 'Europe/Paris',
            },
            'skytonight': {'enabled': True},
        },
        runner=runner,
    )

    scheduler.start()
    fired = stop_event.wait(timeout=5)
    scheduler.stop()

    assert fired, (
        'Missed-run recovery did not trigger the run within 5 s. '
        'The post-night slot should have been restored and fired immediately on startup.'
    )
    assert run_calls, 'Runner was never called despite missed-run recovery.'


# ---------------------------------------------------------------------------
# Additional tests to improve branch/line coverage
# ---------------------------------------------------------------------------


class TestParseLocalDatetime:
    """Cover _parse_local_datetime behavior across valid and invalid inputs."""

    def test_parse_valid_datetime_string(self):
        result = _parse_local_datetime('2026-04-17 22:00', 'Europe/Paris')
        assert result is not None
        assert result.year == 2026
        assert result.month == 4
        assert result.hour == 22

    def test_parse_empty_string_returns_none(self):
        assert _parse_local_datetime('', 'UTC') is None

    def test_parse_not_found_returns_none(self):
        assert _parse_local_datetime('Not found', 'UTC') is None

    def test_parse_invalid_format_returns_none(self):
        assert _parse_local_datetime('not-a-date', 'UTC') is None

    def test_parse_whitespace_value_returns_none(self):
        assert _parse_local_datetime('   ', 'UTC') is None

    def test_parse_none_value_returns_none(self):
        assert _parse_local_datetime(None, 'UTC') is None


class TestIsServerTimeValid:
    """Cover _is_server_time_valid behavior for valid and invalid inputs."""

    def test_returns_false_for_year_before_2024(self):
        t = datetime(2020, 1, 1, tzinfo=ZoneInfo('UTC'))
        assert _is_server_time_valid(t, 'UTC') is False

    def test_returns_true_for_valid_time_and_timezone(self):
        t = datetime(2026, 4, 17, 12, 0, tzinfo=ZoneInfo('UTC'))
        assert _is_server_time_valid(t, 'UTC') is True

    def test_returns_false_for_invalid_timezone(self):
        t = datetime(2026, 4, 17, 12, 0, tzinfo=ZoneInfo('UTC'))
        assert _is_server_time_valid(t, 'Invalid/Zone_XXXX') is False


class TestResolveScheduleEdgeCases:
    """Cover additional resolve_schedule branches."""

    def test_fallback_when_no_location(self):
        """Covers the fallback path when no scheduling candidates are available.

        v1.2: there is always an install-default preset, so the no-candidates
        path is reached via a preset without usable coordinates (lat/lon None).
        """
        config = {
            'locations': [
                {
                    'id': 'sched-loc',
                    'name': 'Broken',
                    'latitude': None,
                    'longitude': None,
                    'timezone': 'UTC',
                    'is_install_default': True,
                }
            ],
            'skytonight': {'enabled': True},
        }
        now = datetime(2026, 4, 17, 12, 0, tzinfo=ZoneInfo('UTC'))
        schedule = resolve_schedule(config, now=now)
        assert schedule.mode == 'fallback-6h'
        assert schedule.next_run is not None

    def test_fallback_when_config_is_not_dict(self):
        """Covers non-dict config path."""
        # Intentionally pass invalid config to verify fallback behavior.
        schedule = resolve_schedule(
            # the test passes a deliberately invalid value
            None,  # pyright: ignore[reportArgumentType]
            now=datetime(2026, 4, 17, 12, 0, tzinfo=ZoneInfo('UTC')),
        )
        assert schedule.mode == 'fallback-6h'

    def test_now_is_none_uses_current_time(self):
        """Covers the now=None branch (current datetime)."""
        config = {
            'location': {'timezone': 'UTC'},
            'skytonight': {'enabled': True},
        }
        schedule = resolve_schedule(config, now=None)
        assert schedule is not None

    def test_fallback_when_nautical_dawn_is_none(self, monkeypatch):
        """Covers skipping dawn-based candidates when nautical dawn is unavailable."""
        config = {
            'location': {
                'latitude': 48.8,
                'longitude': 2.3,
                'timezone': 'Europe/Paris',
            },
            'skytonight': {'enabled': True},
        }
        now = datetime(2026, 4, 17, 12, 0, tzinfo=ZoneInfo('Europe/Paris'))

        class FakeSunService:
            def __init__(self, **kwargs):
                pass

            def get_today_report(self):
                return NS(nautical_dawn=None, nautical_dusk=None)

            def get_tomorrow_report(self):
                return NS(nautical_dawn=None, nautical_dusk=None)

        monkeypatch.setattr('skytonight.skytonight_scheduler.SunService', FakeSunService)
        schedule = resolve_schedule(config, now=now)
        assert schedule.mode == 'fallback-6h'


class TestTwilightReportsCache:
    """resolve_schedule reuses the day's sun reports instead of recomputing them per request."""

    def _config(self):
        return {
            'location': {'latitude': 48.8, 'longitude': 2.3, 'timezone': 'Europe/Paris'},
            'skytonight': {'enabled': True},
        }

    def _fake_sun_service(self, built):
        class FakeSunService:
            def __init__(self, **kwargs):
                built.append(kwargs)

            def get_today_report(self):
                return NS(nautical_dawn=None, nautical_dusk=None)

            def get_tomorrow_report(self):
                return NS(nautical_dawn=None, nautical_dusk=None)

        return FakeSunService

    def test_reports_are_computed_once_per_site_and_day(self, monkeypatch):
        """Status polls in the same day hit the cache; a new day computes the reports again."""
        import datetime as _dt

        from skytonight import skytonight_scheduler as module

        built = []
        monkeypatch.setattr(module, 'SunService', self._fake_sun_service(built))
        monkeypatch.setattr(module, '_twilight_reports_cache', module.LruCache(8))
        today = [_dt.date(2026, 4, 17)]
        monkeypatch.setattr(module, 'date', NS(today=lambda: today[0]))
        now = datetime(2026, 4, 17, 12, 0, tzinfo=ZoneInfo('Europe/Paris'))

        for _ in range(3):
            resolve_schedule(self._config(), now=now)
        assert len(built) == 1

        today[0] = _dt.date(2026, 4, 18)
        resolve_schedule(self._config(), now=now)
        assert len(built) == 2


class TestSchedulerHelperMethods:
    """Cover SkyTonightScheduler._write_status, get_status, trigger_now branches."""

    def _make_scheduler(self, monkeypatch, enabled=True, runner=None):
        stored = {}

        def _save(payload):
            stored.clear()
            stored.update(payload)

        def _load(default=None):
            return dict(stored) if stored else (default or {})

        monkeypatch.setattr('skytonight.skytonight_scheduler.save_scheduler_status', _save)
        monkeypatch.setattr('skytonight.skytonight_scheduler.load_scheduler_status', _load)
        monkeypatch.setattr('skytonight.skytonight_scheduler.ensure_skytonight_directories', lambda: None)
        monkeypatch.setattr('skytonight.skytonight_scheduler.load_calculation_results', lambda *_a, **_k: {})

        if runner is None:

            def runner():
                return {'result': 'ok'}

        sched = SkyTonightScheduler(
            config_loader=lambda: {
                'location': {
                    'name': 'Paris',
                    'latitude': 48.866669,
                    'longitude': 2.33333,
                    'timezone': 'Europe/Paris',
                },
                'skytonight': {'enabled': enabled},
            },
            runner=runner,
        )
        return sched, stored

    def test_write_status_when_disabled_clears_next_run(self, monkeypatch):
        """Covers the disabled-state override branch in _write_status."""
        sched, stored = self._make_scheduler(monkeypatch, enabled=False)
        sched._write_status()
        assert stored.get('next_run') is None
        assert stored.get('mode') == 'disabled'

    def test_write_status_uses_triggered_mode_while_executing(self, monkeypatch):
        """Covers triggered mode/reason display when is_executing is true."""
        sched, stored = self._make_scheduler(monkeypatch, enabled=True)
        sched.is_executing = True
        sched._triggered_mode = 'manual'
        sched._triggered_reason = 'Manually triggered.'
        sched.execution_start_time = datetime.now().astimezone()
        sched._write_status()
        assert stored.get('mode') == 'manual'
        assert stored.get('reason') == 'Manually triggered.'

    def test_write_status_computes_execution_duration(self, monkeypatch):
        """Covers execution_duration_seconds computation while executing."""
        sched, stored = self._make_scheduler(monkeypatch, enabled=True)
        sched.is_executing = True
        sched.execution_start_time = datetime.now().astimezone() - timedelta(seconds=10)
        sched._write_status()
        # Duration should be at least 10 seconds
        assert stored.get('progress', {}).get('execution_duration_seconds', 0) >= 10

    def test_get_status_returns_dict_with_running_key(self, monkeypatch):
        """Covers get_status returning a status dict with runtime state."""
        sched, stored = self._make_scheduler(monkeypatch, enabled=True)
        status = sched.get_status()
        assert 'running' in status

    def test_trigger_now_when_not_locked(self, monkeypatch):
        """Covers trigger_now success path returning a triggered status."""
        sched, _ = self._make_scheduler(monkeypatch, enabled=True)
        result = sched.trigger_now()
        assert result['status'] == 'triggered'

    def test_trigger_now_when_locked_returns_skipped(self, monkeypatch):
        """Covers trigger_now returning skipped status when the execution lock is held."""
        sched, _ = self._make_scheduler(monkeypatch, enabled=True)
        # Acquire the lock so trigger_now sees it as locked
        sched._execution_lock.acquire()
        try:
            result = sched.trigger_now()
            assert result['status'] == 'skipped'
        finally:
            sched._execution_lock.release()

    def test_start_twice_is_idempotent(self, monkeypatch):
        """Covers the _scheduler_started guard ensuring start() is idempotent."""
        monkeypatch.setattr('skytonight.skytonight_scheduler.append_scheduler_log', lambda msg: None)
        monkeypatch.setattr('skytonight.skytonight_scheduler.get_scheduler_trigger_file', lambda: '/tmp/no_trigger')
        monkeypatch.setattr('skytonight.skytonight_scheduler.has_calculation_results', lambda *_a, **_k: True)
        monkeypatch.setattr(
            'skytonight.skytonight_scheduler.resolve_schedule',
            lambda _cfg: SkyTonightSchedule(
                mode='fallback-6h',
                next_run=datetime.now(ZoneInfo('UTC')) + timedelta(hours=6),
                server_time_valid=True,
                reason='test',
                server_time=datetime.now(ZoneInfo('UTC')),
                timezone='UTC',
            ),
        )

        sched, _ = self._make_scheduler(monkeypatch, enabled=False)
        sched.start()
        sched.start()  # Second call must be a no-op
        sched.stop()
        # Thread should only have been created once
        assert sched._scheduler_started is True

    def test_stop_joins_thread(self, monkeypatch):
        """Covers stop() joining the thread and setting running to False."""
        monkeypatch.setattr('skytonight.skytonight_scheduler.append_scheduler_log', lambda msg: None)
        monkeypatch.setattr('skytonight.skytonight_scheduler.get_scheduler_trigger_file', lambda: '/tmp/no_trigger')
        monkeypatch.setattr('skytonight.skytonight_scheduler.has_calculation_results', lambda *_a, **_k: True)
        monkeypatch.setattr(
            'skytonight.skytonight_scheduler.resolve_schedule',
            lambda _cfg: SkyTonightSchedule(
                mode='fallback-6h',
                next_run=datetime.now(ZoneInfo('UTC')) + timedelta(hours=6),
                server_time_valid=True,
                reason='test',
                server_time=datetime.now(ZoneInfo('UTC')),
                timezone='UTC',
            ),
        )

        sched, _ = self._make_scheduler(monkeypatch, enabled=False)
        sched.start()
        sched.stop()
        # After stop the scheduler is no longer running
        assert sched.running is False


class TestSchedulerExecuteCycle:
    """Cover _execute_cycle branches."""

    def _make_scheduler(self, monkeypatch, enabled=True, runner=None):
        stored = {}

        def _save(payload):
            stored.clear()
            stored.update(payload)

        def _load(default=None):
            return dict(stored) if stored else (default or {})

        monkeypatch.setattr('skytonight.skytonight_scheduler.save_scheduler_status', _save)
        monkeypatch.setattr('skytonight.skytonight_scheduler.load_scheduler_status', _load)
        monkeypatch.setattr('skytonight.skytonight_scheduler.ensure_skytonight_directories', lambda: None)
        monkeypatch.setattr('skytonight.skytonight_scheduler.load_calculation_results', lambda *_a, **_k: {})
        monkeypatch.setattr('skytonight.skytonight_scheduler.append_scheduler_log', lambda msg: None)

        if runner is None:

            def runner():
                return {'result': 'ok'}

        config = {
            'location': {
                'name': 'Paris',
                'latitude': 48.866669,
                'longitude': 2.33333,
                'timezone': 'Europe/Paris',
            },
            'skytonight': {'enabled': enabled},
        }
        sched = SkyTonightScheduler(
            config_loader=lambda: config,
            runner=runner,
        )
        return sched, stored

    def test_execute_cycle_succeeds_and_records_run(self, monkeypatch):
        """Covers the happy path of _execute_cycle: runner fires and last_run is recorded."""
        calls = []

        def runner():
            calls.append('ran')
            return {'result': 'ok'}

        sched, stored = self._make_scheduler(monkeypatch, enabled=True, runner=runner)
        sched._execute_cycle(manual_trigger=False)

        assert 'ran' in calls
        assert sched.last_run is not None
        assert sched.last_error is None

    def test_execute_cycle_records_error_on_runner_exception(self, monkeypatch):
        """Covers the exception handler in _execute_cycle recording the error."""

        def bad_runner():
            raise RuntimeError('runner exploded')

        sched, _ = self._make_scheduler(monkeypatch, enabled=True, runner=bad_runner)
        sched._execute_cycle(manual_trigger=False)

        assert sched.last_error == 'runner exploded'
        assert sched.last_result == {}

    def test_wait_doubles_after_each_failed_run(self, monkeypatch):
        """Automatic runs wait 5 minutes after a failure, then twice as long each time, up to an hour."""

        def bad_runner():
            raise RuntimeError('no network')

        now = [1000.0]
        monkeypatch.setattr('skytonight.skytonight_scheduler.time', NS(monotonic=lambda: now[0]))
        sched, _ = self._make_scheduler(monkeypatch, runner=bad_runner)
        waits = []
        for _ in range(6):
            sched._execute_cycle()
            waits.append((sched._retry_at - now[0]) / 60)
        assert waits == [5, 10, 20, 40, 60, 60]

    def test_run_that_leaves_a_location_without_results_counts_as_failed(self, monkeypatch):
        """It would otherwise start again at once, for as long as the location has no results."""
        missing = [True]
        monkeypatch.setattr('skytonight.skytonight_scheduler._any_location_missing_results', lambda _config: missing[0])
        sched, _ = self._make_scheduler(monkeypatch)
        sched._execute_cycle()
        assert sched._retry_at > 0
        assert sched.last_error is None

        missing[0] = False
        sched._execute_cycle()
        assert (sched._failed_runs, sched._retry_at) == (0, 0.0)

    @pytest.mark.parametrize('missing', [False, True], ids=['never-ran', 'missing-results'])
    def test_loop_waits_after_a_failed_run_unless_asked(self, monkeypatch, tmp_path, missing):
        """The loop tries once, then waits; the administrator's button starts a run at once."""
        runs = []

        def bad_runner():
            runs.append(1)
            raise RuntimeError('no network')

        trigger_file = tmp_path / 'trigger'
        rounds = [0]

        def next_round(_seconds):
            """In place of the pause between two rounds: let the run end, then prepare the next round."""
            while sched._execution_lock.locked() or sched.is_executing:
                real_sleep(0.005)
            rounds[0] += 1
            if rounds[0] == 10:
                assert len(runs) == 1
                trigger_file.touch()
            sched.running = rounds[0] < 20

        real_sleep = time.sleep
        module = 'skytonight.skytonight_scheduler'
        monkeypatch.setattr(f'{module}._any_location_missing_results', lambda _config: True)
        monkeypatch.setattr(f'{module}.get_scheduler_trigger_file', lambda: str(trigger_file))
        sched, _ = self._make_scheduler(monkeypatch, runner=bad_runner)
        if missing:
            sched.last_run = datetime.now().astimezone()
        monkeypatch.setattr(f'{module}.time', NS(monotonic=time.monotonic, sleep=next_round))
        sched.running = True
        sched._run_loop()
        assert len(runs) == 2
        assert rounds[0] == 20

    def test_execute_cycle_manual_trigger_sets_mode_to_manual(self, monkeypatch):
        """Covers current_mode set to 'manual' for manual trigger cycles."""
        sched, _ = self._make_scheduler(monkeypatch, enabled=True)
        sched._execute_cycle(manual_trigger=True)
        assert sched.current_mode == 'manual'

    def test_execute_cycle_skips_when_already_locked(self, monkeypatch):
        """Covers the early-return when _execution_lock is already held."""
        sched, _ = self._make_scheduler(monkeypatch, enabled=True)
        sched._execution_lock.acquire()
        try:
            sched.is_executing = True
            sched._execute_cycle(manual_trigger=False)
            # is_executing should be reset to False by the early return
            assert sched.is_executing is False
        finally:
            sched._execution_lock.release()

    def test_execute_cycle_with_app_context(self, monkeypatch):
        """Covers running the cycle inside a Flask app context when app is set."""
        calls = []

        def runner():
            calls.append('ran')
            return {'result': 'with_app'}

        sched, _ = self._make_scheduler(monkeypatch, enabled=True, runner=runner)

        # Provide a fake Flask-like app with app_context()
        class FakeApp:
            def app_context(self):
                @contextmanager
                def ctx():
                    yield

                return ctx()

        sched.app = FakeApp()
        sched._execute_cycle(manual_trigger=False)
        assert 'ran' in calls


class TestSchedulerInitFromPersistedStatus:
    """Cover SkyTonightScheduler.__init__ branches that read stored status."""

    def _monkeypatch_storage(self, monkeypatch, stored_status):
        stored = dict(stored_status)
        monkeypatch.setattr('skytonight.skytonight_scheduler.save_scheduler_status', lambda p: None)
        monkeypatch.setattr('skytonight.skytonight_scheduler.load_scheduler_status', lambda default=None: dict(stored))
        monkeypatch.setattr('skytonight.skytonight_scheduler.ensure_skytonight_directories', lambda: None)

    def test_restores_last_run_from_status(self, monkeypatch):
        """Covers restoring last_run from a valid ISO string in persisted status."""
        last_run_dt = datetime(2026, 4, 17, 3, 0, tzinfo=ZoneInfo('UTC'))
        self._monkeypatch_storage(monkeypatch, {'last_run': last_run_dt.isoformat()})
        monkeypatch.setattr('skytonight.skytonight_scheduler.load_calculation_results', lambda *_a, **_k: {})

        sched = SkyTonightScheduler(
            config_loader=lambda: {'location': {'timezone': 'UTC'}, 'skytonight': {}},
            runner=lambda: {},
        )
        assert sched.last_run is not None
        assert sched.last_run.year == 2026

    def test_invalid_last_run_iso_gives_none(self, monkeypatch):
        """Covers last_run left as None when the stored ISO string is invalid."""
        self._monkeypatch_storage(monkeypatch, {'last_run': 'not-a-datetime'})
        monkeypatch.setattr('skytonight.skytonight_scheduler.load_calculation_results', lambda *_a, **_k: {})

        sched = SkyTonightScheduler(
            config_loader=lambda: {'location': {'timezone': 'UTC'}, 'skytonight': {}},
            runner=lambda: {},
        )
        assert sched.last_run is None

    def test_last_error_non_string_coerced(self, monkeypatch):
        """Covers non-string last_error coerced to str on restore."""
        self._monkeypatch_storage(monkeypatch, {'last_error': 42})
        monkeypatch.setattr('skytonight.skytonight_scheduler.load_calculation_results', lambda *_a, **_k: {})

        sched = SkyTonightScheduler(
            config_loader=lambda: {'location': {'timezone': 'UTC'}, 'skytonight': {}},
            runner=lambda: {},
        )
        assert sched.last_error == '42'

    def test_last_result_non_dict_wrapped(self, monkeypatch):
        """Covers non-dict last_result wrapped in a dict on restore."""
        self._monkeypatch_storage(monkeypatch, {'last_result': 'some-string'})
        monkeypatch.setattr('skytonight.skytonight_scheduler.load_calculation_results', lambda *_a, **_k: {})

        sched = SkyTonightScheduler(
            config_loader=lambda: {'location': {'timezone': 'UTC'}, 'skytonight': {}},
            runner=lambda: {},
        )
        assert sched.last_result == {'result': 'some-string'}

    def test_backfill_from_calc_cache_when_no_last_result(self, monkeypatch):
        """Covers defensive backfill of last_result from the calculation cache."""
        self._monkeypatch_storage(monkeypatch, {})
        # Provide a calc cache with useful metadata
        calc_cache = {
            'metadata': {
                'night_start': '2026-04-17T21:00:00+00:00',
                'night_end': '2026-04-18T05:00:00+00:00',
                'counts': {'deep_sky': 10, 'bodies': 3, 'comets': 0},
            }
        }
        monkeypatch.setattr('skytonight.skytonight_scheduler.load_calculation_results', lambda *_a, **_k: calc_cache)

        sched = SkyTonightScheduler(
            config_loader=lambda: {'location': {'timezone': 'UTC'}, 'skytonight': {}},
            runner=lambda: {},
        )
        assert 'calculation' in sched.last_result
        assert sched.last_result['calculation']['counts']['deep_sky'] == 10

    def test_committed_next_run_restored_from_status(self, monkeypatch):
        """Covers restoring _committed_next_run from a valid ISO string in persisted status."""
        future = datetime(2026, 4, 18, 22, 0, tzinfo=ZoneInfo('UTC'))
        self._monkeypatch_storage(monkeypatch, {'next_run': future.isoformat()})
        monkeypatch.setattr('skytonight.skytonight_scheduler.load_calculation_results', lambda *_a, **_k: {})

        sched = SkyTonightScheduler(
            config_loader=lambda: {'location': {'timezone': 'UTC'}, 'skytonight': {}},
            runner=lambda: {},
        )
        assert sched._committed_next_run is not None
        assert sched._committed_next_run.year == 2026

    def test_invalid_next_run_iso_leaves_none(self, monkeypatch):
        """Covers _committed_next_run left as None when the stored ISO string is invalid."""
        self._monkeypatch_storage(monkeypatch, {'next_run': 'bad-iso'})
        monkeypatch.setattr('skytonight.skytonight_scheduler.load_calculation_results', lambda *_a, **_k: {})

        sched = SkyTonightScheduler(
            config_loader=lambda: {'location': {'timezone': 'UTC'}, 'skytonight': {}},
            runner=lambda: {},
        )
        assert sched._committed_next_run is None

    def test_duration_stored_in_status(self, monkeypatch):
        """Covers restoring last_execution_duration_seconds from persisted status."""
        self._monkeypatch_storage(monkeypatch, {'progress': {'last_execution_duration_seconds': 42}})
        monkeypatch.setattr('skytonight.skytonight_scheduler.load_calculation_results', lambda *_a, **_k: {})

        sched = SkyTonightScheduler(
            config_loader=lambda: {'location': {'timezone': 'UTC'}, 'skytonight': {}},
            runner=lambda: {},
        )
        assert sched.last_execution_duration_seconds == 42


class TestRunLoopBranches:
    """Cover _run_loop branches by running the scheduler with controlled config/state."""

    def _setup_monkeypatches(
        self, monkeypatch, stored_status=None, enable_trigger=False, trigger_path='/tmp/no_sk_trigger'
    ):
        stored = dict(stored_status or {})

        def _save(payload):
            stored.clear()
            stored.update(payload)

        def _load(default=None):
            return dict(stored) if stored else (default or {})

        monkeypatch.setattr('skytonight.skytonight_scheduler.save_scheduler_status', _save)
        monkeypatch.setattr('skytonight.skytonight_scheduler.load_scheduler_status', _load)
        monkeypatch.setattr('skytonight.skytonight_scheduler.ensure_skytonight_directories', lambda: None)
        monkeypatch.setattr('skytonight.skytonight_scheduler.load_calculation_results', lambda *_a, **_k: {})
        monkeypatch.setattr('skytonight.skytonight_scheduler.append_scheduler_log', lambda msg: None)
        monkeypatch.setattr('skytonight.skytonight_scheduler.has_calculation_results', lambda *_a, **_k: True)
        monkeypatch.setattr('skytonight.skytonight_scheduler.get_scheduler_trigger_file', lambda: trigger_path)
        return stored

    def test_loop_fires_immediately_when_last_run_is_none(self, monkeypatch, tmp_path):
        """Covers should_run=True on the first iteration when last_run is None."""
        self._setup_monkeypatches(monkeypatch)
        done_event = threading.Event()
        calls = []
        now_utc = datetime.now(ZoneInfo('UTC'))

        future_run = now_utc + timedelta(hours=6)

        monkeypatch.setattr(
            'skytonight.skytonight_scheduler.resolve_schedule',
            lambda _cfg: SkyTonightSchedule(
                mode='fallback-6h',
                next_run=future_run,
                server_time_valid=True,
                reason='test',
                server_time=now_utc,
                timezone='UTC',
            ),
        )

        def runner():
            calls.append('ran')
            done_event.set()
            return {'result': 'ok'}

        sched = SkyTonightScheduler(
            config_loader=lambda: {'location': {'timezone': 'UTC'}, 'skytonight': {'enabled': True}},
            runner=runner,
        )
        sched.start()
        fired = done_event.wait(timeout=5)
        sched.stop()
        assert fired, 'Runner should fire on first loop iteration when last_run is None'
        assert calls

    def test_loop_fires_when_missing_calculation_results(self, monkeypatch):
        """Covers should_run=True when calculation results are absent despite a recent last_run."""
        self._setup_monkeypatches(monkeypatch)
        monkeypatch.setattr('skytonight.skytonight_scheduler.has_calculation_results', lambda *_a, **_k: False)
        done_event = threading.Event()
        calls = []

        # Set last_run so should_run is False initially
        last_run = datetime.now(ZoneInfo('UTC')) - timedelta(hours=2)

        future_run = datetime.now(ZoneInfo('UTC')) + timedelta(hours=6)

        monkeypatch.setattr(
            'skytonight.skytonight_scheduler.resolve_schedule',
            lambda _cfg: SkyTonightSchedule(
                mode='fallback-6h',
                next_run=future_run,
                server_time_valid=True,
                reason='test',
                server_time=datetime.now(ZoneInfo('UTC')),
                timezone='UTC',
            ),
        )

        def runner():
            calls.append('ran')
            done_event.set()
            return {'result': 'ok'}

        sched = SkyTonightScheduler(
            config_loader=lambda: {'location': {'timezone': 'UTC'}, 'skytonight': {'enabled': True}},
            runner=runner,
        )
        sched.last_run = last_run  # Override to avoid first-run trigger
        sched.start()
        fired = done_event.wait(timeout=5)
        sched.stop()
        assert fired, 'Runner should fire when calculation results are missing'

    def test_loop_handles_manual_trigger_file(self, monkeypatch, tmp_path):
        """Covers manual trigger file detection causing the runner to fire."""
        trigger_file = str(tmp_path / 'skytonight_trigger')
        # Create the trigger file so os.path.exists returns True
        with open(trigger_file, 'w') as f:
            f.write('')

        self._setup_monkeypatches(monkeypatch, trigger_path=trigger_file)

        done_event = threading.Event()
        calls = []

        last_run = datetime.now(ZoneInfo('UTC')) - timedelta(hours=1)
        future_run = datetime.now(ZoneInfo('UTC')) + timedelta(hours=6)

        monkeypatch.setattr(
            'skytonight.skytonight_scheduler.resolve_schedule',
            lambda _cfg: SkyTonightSchedule(
                mode='fallback-6h',
                next_run=future_run,
                server_time_valid=True,
                reason='test',
                server_time=datetime.now(ZoneInfo('UTC')),
                timezone='UTC',
            ),
        )

        def runner():
            calls.append('ran')
            done_event.set()
            return {'result': 'manual_ok'}

        sched = SkyTonightScheduler(
            config_loader=lambda: {'location': {'timezone': 'UTC'}, 'skytonight': {'enabled': True}},
            runner=runner,
        )
        sched.last_run = last_run
        sched._committed_next_run = future_run  # Far in future
        sched.start()
        fired = done_event.wait(timeout=5)
        sched.stop()
        assert fired, 'Manual trigger file should trigger the runner'

    def test_loop_respects_committed_next_run(self, monkeypatch):
        """Covers runner firing when server_time has passed _committed_next_run."""
        self._setup_monkeypatches(monkeypatch)
        done_event = threading.Event()
        calls = []

        # Set committed_next_run to the past so the check fires
        past_slot = datetime.now(ZoneInfo('UTC')) - timedelta(minutes=5)
        last_run = datetime.now(ZoneInfo('UTC')) - timedelta(hours=2)
        future_run = datetime.now(ZoneInfo('UTC')) + timedelta(hours=6)

        monkeypatch.setattr(
            'skytonight.skytonight_scheduler.resolve_schedule',
            lambda _cfg: SkyTonightSchedule(
                mode='fallback-6h',
                next_run=future_run,
                server_time_valid=True,
                reason='test',
                server_time=datetime.now(ZoneInfo('UTC')),
                timezone='UTC',
            ),
        )

        def runner():
            calls.append('ran')
            done_event.set()
            return {'result': 'ok'}

        sched = SkyTonightScheduler(
            config_loader=lambda: {'location': {'timezone': 'UTC'}, 'skytonight': {'enabled': True}},
            runner=runner,
        )
        sched.last_run = last_run
        sched._committed_next_run = past_slot  # Past slot → should fire
        sched.start()
        fired = done_event.wait(timeout=5)
        sched.stop()
        assert fired, 'Runner should fire when server_time >= committed_next_run'

    def test_loop_cache_ready_event_path(self, monkeypatch):
        """Covers _wait_for_initial_cache_ready executing when the cache event is already set."""
        self._setup_monkeypatches(monkeypatch)
        done_event = threading.Event()
        calls = []

        future_run = datetime.now(ZoneInfo('UTC')) + timedelta(hours=6)
        monkeypatch.setattr(
            'skytonight.skytonight_scheduler.resolve_schedule',
            lambda _cfg: SkyTonightSchedule(
                mode='fallback-6h',
                next_run=future_run,
                server_time_valid=True,
                reason='test',
                server_time=datetime.now(ZoneInfo('UTC')),
                timezone='UTC',
            ),
        )

        def runner():
            calls.append('ran')
            done_event.set()
            return {'result': 'ok'}

        # cache_ready_event that is already set → the wait returns True immediately
        cache_event = threading.Event()
        cache_event.set()

        sched = SkyTonightScheduler(
            config_loader=lambda: {'location': {'timezone': 'UTC'}, 'skytonight': {'enabled': True}},
            runner=runner,
            cache_ready_event=cache_event,
        )
        sched.start()
        fired = done_event.wait(timeout=5)
        sched.stop()
        assert fired, 'Runner should fire after cache_ready_event is set'
        assert sched._cache_ready_waited is True

    def test_loop_write_status_with_get_calculation_progress_exception(self, monkeypatch):
        """Covers _write_status falling back gracefully when get_calculation_progress raises."""
        self._setup_monkeypatches(monkeypatch)

        # Make get_calculation_progress raise inside _write_status
        with patch('skytonight.skytonight_calculator.get_calculation_progress', side_effect=Exception('calc broken')):
            stored = {}

            def _save(payload):
                stored.update(payload)

            monkeypatch.setattr('skytonight.skytonight_scheduler.save_scheduler_status', _save)

            monkeypatch.setattr('skytonight.skytonight_scheduler.load_scheduler_status', lambda default=None: {})
            monkeypatch.setattr('skytonight.skytonight_scheduler.load_calculation_results', lambda *_a, **_k: {})

            sched = SkyTonightScheduler(
                config_loader=lambda: {'location': {'timezone': 'UTC'}, 'skytonight': {'enabled': False}},
                runner=lambda: {},
            )
            # Should not raise; exception is caught
            sched._write_status()
            # calc_progress falls back to {} → progress key exists in payload
            assert 'progress' in stored

    def test_loop_advance_committed_next_run_when_last_run_reached_slot(self, monkeypatch):
        """Covers _committed_next_run advancing to the new schedule when last_run has passed the committed slot."""
        self._setup_monkeypatches(monkeypatch)

        past_committed = datetime.now(ZoneInfo('UTC')) - timedelta(hours=2)
        recent_run = datetime.now(ZoneInfo('UTC')) - timedelta(hours=1)  # >= committed
        future_run = datetime.now(ZoneInfo('UTC')) + timedelta(hours=6)

        done_event = threading.Event()
        calls = []

        monkeypatch.setattr(
            'skytonight.skytonight_scheduler.resolve_schedule',
            lambda _cfg: SkyTonightSchedule(
                mode='fallback-6h',
                next_run=future_run,
                server_time_valid=True,
                reason='test',
                server_time=datetime.now(ZoneInfo('UTC')),
                timezone='UTC',
            ),
        )

        def runner():
            calls.append('ran')
            done_event.set()
            return {'result': 'ok'}

        sched = SkyTonightScheduler(
            config_loader=lambda: {'location': {'timezone': 'UTC'}, 'skytonight': {'enabled': True}},
            runner=runner,
        )
        sched.last_run = recent_run
        sched._committed_next_run = past_committed
        # since last_run >= committed_next_run, the loop should advance to future_run
        # and then also fire (committed was in past → server_time >= committed)
        sched.start()
        done_event.wait(timeout=5)
        sched.stop()
        # After loop runs, committed_next_run should have been advanced to future_run
        assert sched._committed_next_run == future_run


class TestSchedulerInitFromStoredStatus:
    """Cover missing lines in __init__ status-restore branches."""

    def test_last_error_non_empty_string_is_stored(self, monkeypatch):
        """last_error is a non-empty string → self.last_error = stored_last_error."""
        stored = {'last_error': 'something went wrong'}
        monkeypatch.setattr('skytonight.skytonight_scheduler.load_scheduler_status', lambda default=None: stored)
        monkeypatch.setattr('skytonight.skytonight_scheduler.ensure_skytonight_directories', lambda: None)
        monkeypatch.setattr('skytonight.skytonight_scheduler.load_calculation_results', lambda *_a, **_k: {})
        sched = SkyTonightScheduler(config_loader=lambda: {}, runner=lambda: {})
        assert sched.last_error == 'something went wrong'

    def test_last_error_non_string_non_none_is_converted(self, monkeypatch):
        """last_error is non-None non-str → str(stored_last_error)."""
        stored = {'last_error': 42}
        monkeypatch.setattr('skytonight.skytonight_scheduler.load_scheduler_status', lambda default=None: stored)
        monkeypatch.setattr('skytonight.skytonight_scheduler.ensure_skytonight_directories', lambda: None)
        monkeypatch.setattr('skytonight.skytonight_scheduler.load_calculation_results', lambda *_a, **_k: {})
        sched = SkyTonightScheduler(config_loader=lambda: {}, runner=lambda: {})
        assert sched.last_error == '42'

    def test_invalid_duration_is_none(self, monkeypatch):
        """stored duration raises TypeError/ValueError → last_execution_duration_seconds = None."""
        stored = {'progress': {'last_execution_duration_seconds': 'not_a_number'}}
        monkeypatch.setattr('skytonight.skytonight_scheduler.load_scheduler_status', lambda default=None: stored)
        monkeypatch.setattr('skytonight.skytonight_scheduler.ensure_skytonight_directories', lambda: None)
        monkeypatch.setattr('skytonight.skytonight_scheduler.load_calculation_results', lambda *_a, **_k: {})
        sched = SkyTonightScheduler(config_loader=lambda: {}, runner=lambda: {})
        assert sched.last_execution_duration_seconds is None

    def test_backfill_exception_is_swallowed(self, monkeypatch):
        """exception in backfill → pass (no crash)."""
        stored = {}  # empty → enters backfill try block

        def _raise_disk_error(*_a, **_k):
            raise RuntimeError("disk error")

        monkeypatch.setattr('skytonight.skytonight_scheduler.load_scheduler_status', lambda default=None: stored)
        monkeypatch.setattr('skytonight.skytonight_scheduler.ensure_skytonight_directories', lambda: None)
        monkeypatch.setattr('skytonight.skytonight_scheduler.load_calculation_results', _raise_disk_error)
        # Should not raise
        sched = SkyTonightScheduler(config_loader=lambda: {}, runner=lambda: {})
        assert sched.last_result == {}


class TestSchedulerStopWithNoThread:
    """Cover stop() when thread is None (scheduler never started)."""

    def test_stop_without_start_does_not_crash(self, monkeypatch):
        """Covers stop() not crashing when the thread was never created."""
        monkeypatch.setattr('skytonight.skytonight_scheduler.load_scheduler_status', lambda default=None: {})
        monkeypatch.setattr('skytonight.skytonight_scheduler.ensure_skytonight_directories', lambda: None)
        monkeypatch.setattr('skytonight.skytonight_scheduler.load_calculation_results', lambda *_a, **_k: {})
        monkeypatch.setattr('skytonight.skytonight_scheduler.save_scheduler_status', lambda _: None)
        monkeypatch.setattr(
            'skytonight.skytonight_scheduler.resolve_schedule',
            lambda _: SkyTonightSchedule(
                mode='disabled',
                next_run=None,
                server_time_valid=False,
                reason='',
                server_time=datetime.now(),
                timezone='UTC',
            ),
        )
        sched = SkyTonightScheduler(config_loader=lambda: {}, runner=lambda: {})
        assert sched.thread is None
        sched.stop()  # Should not raise; thread is None so join is skipped


class TestResolveSchedulePastCandidates:
    """Cover fallback when all dawn/dusk candidates are in the past."""

    def test_all_candidates_in_past_uses_fallback(self):
        """Covers fallback mode when all dawn/dusk candidates are ≤ current_time."""
        config = _base_config()
        # Use a fixed reference time to keep this test deterministic while ensuring
        # schedule candidates are treated as past for this scenario.
        far_future = datetime(2026, 12, 31, 23, 59, tzinfo=ZoneInfo('Europe/Paris'))
        schedule = resolve_schedule(config, now=far_future)
        assert schedule.mode == 'fallback-6h'


class TestRunLoopMissedRunFalseBranch:
    """Cover missed-run recovery when the missed slot is still in the future."""

    def test_no_recovery_when_slot_is_in_future(self, monkeypatch):
        """Covers missed-run recovery being skipped when the slot is still in the future."""
        future_next_run = datetime.now(ZoneInfo('Europe/Paris')) + timedelta(hours=4)
        last_run = datetime.now(ZoneInfo('Europe/Paris')) - timedelta(hours=6)
        # night_end is 3 hours in the future → missed_slot = 4h from now → in future
        night_end = datetime.now(ZoneInfo('Europe/Paris')) + timedelta(hours=3)

        stored_status = {
            'last_run': last_run.isoformat(),
            'next_run': future_next_run.isoformat(),
            'last_result': {'calculation': {'night_end': night_end.isoformat()}},
        }

        def _load_status(default=None):
            return dict(stored_status)

        def _save_status(payload):
            stored_status.clear()
            stored_status.update(payload)

        stopped_event = threading.Event()

        call_count = [0]

        def mock_resolve(config):
            call_count[0] += 1
            if call_count[0] >= 2:
                # Stop after second resolve call
                sched.running = False
                stopped_event.set()
            return SkyTonightSchedule(
                mode='pre-nautical-night',
                next_run=future_next_run,
                server_time_valid=True,
                reason='test',
                server_time=datetime.now(ZoneInfo('Europe/Paris')),
                timezone='Europe/Paris',
            )

        monkeypatch.setattr('skytonight.skytonight_scheduler.save_scheduler_status', _save_status)
        monkeypatch.setattr('skytonight.skytonight_scheduler.load_scheduler_status', _load_status)
        monkeypatch.setattr('skytonight.skytonight_scheduler.has_calculation_results', lambda *_a, **_k: True)
        monkeypatch.setattr('skytonight.skytonight_scheduler.ensure_skytonight_directories', lambda: None)
        monkeypatch.setattr(
            'skytonight.skytonight_scheduler.get_scheduler_trigger_file', lambda: '/tmp/nonexistent_st2'
        )
        monkeypatch.setattr('skytonight.skytonight_scheduler.append_scheduler_log', lambda msg: None)
        monkeypatch.setattr('skytonight.skytonight_scheduler.resolve_schedule', mock_resolve)
        monkeypatch.setattr('skytonight.skytonight_scheduler.time.sleep', lambda _: None)

        sched = SkyTonightScheduler(
            config_loader=lambda: {'location': {'timezone': 'Europe/Paris'}, 'skytonight': {'enabled': True}},
            runner=lambda: {'result': 'ok'},
        )
        sched.start()
        stopped_event.wait(timeout=5)
        sched.stop()
        # Recovery was NOT triggered since slot is in the future
        assert sched._committed_next_run != last_run  # Not restored to missed slot


class TestRunLoopTriggerFileException:
    """Cover exception when removing trigger file."""

    def test_trigger_file_remove_exception_is_logged(self, monkeypatch, tmp_path):
        """os.remove raises → error logged, scheduler continues."""
        trigger_file = tmp_path / "skt.trigger"
        trigger_file.touch()

        def _save_status(payload):
            pass

        stopped_event = threading.Event()
        call_count = [0]

        def mock_resolve(config):
            call_count[0] += 1
            if call_count[0] >= 2:
                sched.running = False
                stopped_event.set()
            return SkyTonightSchedule(
                mode='pre-nautical-night',
                next_run=datetime.now(ZoneInfo('UTC')) + timedelta(hours=4),
                server_time_valid=True,
                reason='test',
                server_time=datetime.now(ZoneInfo('UTC')),
                timezone='UTC',
            )

        original_remove = os.remove

        def failing_remove(path):
            if str(path) == str(trigger_file):
                raise PermissionError("simulated remove failure")
            return original_remove(path)

        monkeypatch.setattr('skytonight.skytonight_scheduler.save_scheduler_status', _save_status)
        monkeypatch.setattr('skytonight.skytonight_scheduler.load_scheduler_status', lambda default=None: {})
        monkeypatch.setattr('skytonight.skytonight_scheduler.has_calculation_results', lambda *_a, **_k: True)
        monkeypatch.setattr('skytonight.skytonight_scheduler.ensure_skytonight_directories', lambda: None)
        monkeypatch.setattr('skytonight.skytonight_scheduler.get_scheduler_trigger_file', lambda: str(trigger_file))
        monkeypatch.setattr('skytonight.skytonight_scheduler.append_scheduler_log', lambda msg: None)
        monkeypatch.setattr('skytonight.skytonight_scheduler.resolve_schedule', mock_resolve)
        monkeypatch.setattr('skytonight.skytonight_scheduler.os.remove', failing_remove)
        monkeypatch.setattr('skytonight.skytonight_scheduler.time.sleep', lambda _: None)

        sched = SkyTonightScheduler(
            config_loader=lambda: {'location': {'timezone': 'UTC'}, 'skytonight': {'enabled': True}},
            runner=lambda: {'result': 'ok'},
        )
        sched.last_run = datetime.now()  # prevent auto-run
        sched.start()
        stopped_event.wait(timeout=5)
        sched.stop()
        assert call_count[0] >= 1  # loop ran at least once


class TestRunLoopMissedRunRecoveryException:
    """Cover exception in startup missed-run recovery block."""

    def test_exception_in_load_status_is_swallowed(self, monkeypatch):
        """load_scheduler_status raises inside try → warning logged, loop continues."""
        future_next_run = datetime.now(ZoneInfo('UTC')) + timedelta(hours=4)
        last_run = datetime.now(ZoneInfo('UTC')) - timedelta(hours=6)

        stored_status = {
            'last_run': last_run.isoformat(),
            'next_run': future_next_run.isoformat(),
            'last_result': {'calculation': {}},
        }
        call_count = [0]

        def _load_status(default=None):
            call_count[0] += 1
            if call_count[0] == 1:
                return dict(stored_status)  # First call (in __init__) succeeds
            raise RuntimeError("simulated disk error in loop")  # Second call (in _run_loop) raises

        stopped_event = threading.Event()
        resolve_calls = [0]

        def mock_resolve(config):
            resolve_calls[0] += 1
            if resolve_calls[0] >= 1:
                sched.running = False
                stopped_event.set()
            return SkyTonightSchedule(
                mode='pre-nautical-night',
                next_run=future_next_run,
                server_time_valid=True,
                reason='test',
                server_time=datetime.now(ZoneInfo('UTC')),
                timezone='UTC',
            )

        monkeypatch.setattr('skytonight.skytonight_scheduler.save_scheduler_status', lambda _: None)
        monkeypatch.setattr('skytonight.skytonight_scheduler.load_scheduler_status', _load_status)
        monkeypatch.setattr('skytonight.skytonight_scheduler.has_calculation_results', lambda *_a, **_k: True)
        monkeypatch.setattr('skytonight.skytonight_scheduler.ensure_skytonight_directories', lambda: None)
        monkeypatch.setattr(
            'skytonight.skytonight_scheduler.get_scheduler_trigger_file', lambda: '/tmp/nonexistent_st3'
        )
        monkeypatch.setattr('skytonight.skytonight_scheduler.append_scheduler_log', lambda msg: None)
        monkeypatch.setattr('skytonight.skytonight_scheduler.resolve_schedule', mock_resolve)
        monkeypatch.setattr('skytonight.skytonight_scheduler.time.sleep', lambda _: None)

        sched = SkyTonightScheduler(
            config_loader=lambda: {'location': {'timezone': 'UTC'}, 'skytonight': {'enabled': True}},
            runner=lambda: {'result': 'ok'},
        )
        sched.start()
        stopped_event.wait(timeout=5)
        sched.stop()
        assert resolve_calls[0] >= 1


class TestRunLoopScheduleNextRunNone:
    """Cover _committed_next_run update being skipped when schedule.next_run is None."""

    def test_next_run_none_skips_committed_update(self, monkeypatch):
        """Covers _committed_next_run staying None when the schedule provides no next_run."""
        stopped_event = threading.Event()
        resolve_calls = [0]

        def mock_resolve(config):
            resolve_calls[0] += 1
            if resolve_calls[0] >= 2:
                sched.running = False
                stopped_event.set()
            return SkyTonightSchedule(
                mode='disabled',
                next_run=None,  # no next_run → committed_next_run update is skipped
                server_time_valid=True,
                reason='disabled',
                server_time=datetime.now(ZoneInfo('UTC')),
                timezone='UTC',
            )

        monkeypatch.setattr('skytonight.skytonight_scheduler.save_scheduler_status', lambda _: None)
        monkeypatch.setattr('skytonight.skytonight_scheduler.load_scheduler_status', lambda default=None: {})
        monkeypatch.setattr('skytonight.skytonight_scheduler.has_calculation_results', lambda *_a, **_k: True)
        monkeypatch.setattr('skytonight.skytonight_scheduler.ensure_skytonight_directories', lambda: None)
        monkeypatch.setattr(
            'skytonight.skytonight_scheduler.get_scheduler_trigger_file', lambda: '/tmp/nonexistent_st4'
        )
        monkeypatch.setattr('skytonight.skytonight_scheduler.append_scheduler_log', lambda msg: None)
        monkeypatch.setattr('skytonight.skytonight_scheduler.resolve_schedule', mock_resolve)
        monkeypatch.setattr('skytonight.skytonight_scheduler.time.sleep', lambda _: None)

        sched = SkyTonightScheduler(
            config_loader=lambda: {'location': {'timezone': 'UTC'}, 'skytonight': {'enabled': True}},
            runner=lambda: {'result': 'ok'},
        )
        sched.last_run = datetime.now()  # prevent auto-run (not None)
        sched.start()
        stopped_event.wait(timeout=5)
        sched.stop()
        assert resolve_calls[0] >= 1
        assert sched._committed_next_run is None  # Was never updated since next_run was always None


class TestRunLoopCommittedNextRunUnchanged:
    """Cover no debug log when _committed_next_run already equals the resolved next_run."""

    def test_no_debug_log_when_next_run_unchanged(self, monkeypatch):
        """Covers the no-op path when committed_next_run already equals schedule.next_run."""
        specific_time = datetime.now(ZoneInfo('UTC')) + timedelta(hours=4)

        stopped_event = threading.Event()
        resolve_calls = [0]

        def mock_resolve(config):
            resolve_calls[0] += 1
            if resolve_calls[0] >= 2:
                sched.running = False
                stopped_event.set()
            return SkyTonightSchedule(
                mode='pre-nautical-night',
                next_run=specific_time,  # same as committed_next_run → no debug log emitted
                server_time_valid=True,
                reason='test',
                server_time=datetime.now(ZoneInfo('UTC')),
                timezone='UTC',
            )

        monkeypatch.setattr('skytonight.skytonight_scheduler.save_scheduler_status', lambda _: None)
        monkeypatch.setattr('skytonight.skytonight_scheduler.load_scheduler_status', lambda default=None: {})
        monkeypatch.setattr('skytonight.skytonight_scheduler.has_calculation_results', lambda *_a, **_k: True)
        monkeypatch.setattr('skytonight.skytonight_scheduler.ensure_skytonight_directories', lambda: None)
        monkeypatch.setattr(
            'skytonight.skytonight_scheduler.get_scheduler_trigger_file', lambda: '/tmp/nonexistent_st5'
        )
        monkeypatch.setattr('skytonight.skytonight_scheduler.append_scheduler_log', lambda msg: None)
        monkeypatch.setattr('skytonight.skytonight_scheduler.resolve_schedule', mock_resolve)
        monkeypatch.setattr('skytonight.skytonight_scheduler.time.sleep', lambda _: None)

        sched = SkyTonightScheduler(
            config_loader=lambda: {'location': {'timezone': 'UTC'}, 'skytonight': {'enabled': True}},
            runner=lambda: {'result': 'ok'},
        )
        sched.last_run = specific_time  # last_run >= committed_next_run → inner if is True
        sched._committed_next_run = specific_time  # Same as what resolve returns
        sched.start()
        stopped_event.wait(timeout=5)
        sched.stop()
        assert resolve_calls[0] >= 1
        assert sched._committed_next_run == specific_time  # already equal, so unchanged


class TestRunLoopCacheReadyElseBranch:
    """Cover the elif branch setting _cache_ready_waited on a manual trigger without cache event wait."""

    def test_cache_ready_elif_branch_manual_trigger(self, monkeypatch, tmp_path):
        """Covers _cache_ready_waited set to True via the elif branch on a manual trigger."""
        trigger_file = tmp_path / "skt2.trigger"
        trigger_file.touch()

        run_event = threading.Event()
        run_calls = []

        def runner():
            run_calls.append('ran')
            run_event.set()
            return {'result': 'ok'}

        cache_event = threading.Event()
        cache_event.set()  # already set → "cache ready"

        stopped_event = threading.Event()
        resolve_calls = [0]

        def mock_resolve(config):
            resolve_calls[0] += 1
            if resolve_calls[0] > 3:
                sched.running = False
                stopped_event.set()
            return SkyTonightSchedule(
                mode='pre-nautical-night',
                next_run=datetime.now(ZoneInfo('UTC')) + timedelta(hours=4),
                server_time_valid=True,
                reason='test',
                server_time=datetime.now(ZoneInfo('UTC')),
                timezone='UTC',
            )

        monkeypatch.setattr('skytonight.skytonight_scheduler.save_scheduler_status', lambda _: None)
        monkeypatch.setattr('skytonight.skytonight_scheduler.load_scheduler_status', lambda default=None: {})
        monkeypatch.setattr('skytonight.skytonight_scheduler.has_calculation_results', lambda *_a, **_k: True)
        monkeypatch.setattr('skytonight.skytonight_scheduler.ensure_skytonight_directories', lambda: None)
        monkeypatch.setattr('skytonight.skytonight_scheduler.get_scheduler_trigger_file', lambda: str(trigger_file))
        monkeypatch.setattr('skytonight.skytonight_scheduler.append_scheduler_log', lambda msg: None)
        monkeypatch.setattr('skytonight.skytonight_scheduler.resolve_schedule', mock_resolve)
        monkeypatch.setattr('skytonight.skytonight_scheduler.time.sleep', lambda _: None)

        sched = SkyTonightScheduler(
            config_loader=lambda: {'location': {'timezone': 'UTC'}, 'skytonight': {'enabled': True}},
            runner=runner,
            cache_ready_event=cache_event,
        )
        sched.start()
        run_event.wait(timeout=5)
        sched.stop()
        assert len(run_calls) >= 1


class TestRunLoopCacheReadyTimeoutAndAlreadyWaited:
    """Cover cache event wait timeout and the already-waited skip path."""

    def _common_patches(self, monkeypatch):
        monkeypatch.setattr('skytonight.skytonight_scheduler.save_scheduler_status', lambda _: None)
        monkeypatch.setattr('skytonight.skytonight_scheduler.load_scheduler_status', lambda default=None: {})
        monkeypatch.setattr('skytonight.skytonight_scheduler.has_calculation_results', lambda *_a, **_k: True)
        monkeypatch.setattr('skytonight.skytonight_scheduler.ensure_skytonight_directories', lambda: None)
        monkeypatch.setattr('skytonight.skytonight_scheduler.append_scheduler_log', lambda msg: None)
        monkeypatch.setattr(
            'skytonight.skytonight_scheduler.get_scheduler_trigger_file', lambda: '/tmp/nonexistent_trigger_skt_x99'
        )

    def test_cache_ready_wait_times_out_then_run_proceeds(self, monkeypatch):
        """Covers _cache_ready_event.wait timing out: warning is logged and the run proceeds."""
        self._common_patches(monkeypatch)

        run_event = threading.Event()
        run_calls = []

        def runner():
            run_calls.append('ran')
            run_event.set()
            return {'result': 'ok'}

        class _TimedOutEvent:
            def is_set(self):
                return False

            def wait(self, timeout=None):
                return False

        iter_count = [0]

        def mock_resolve(config):
            iter_count[0] += 1
            if iter_count[0] > 5:
                sched.running = False
            return SkyTonightSchedule(
                mode='pre-nautical-night',
                next_run=datetime.now(ZoneInfo('UTC')) + timedelta(hours=4),
                server_time_valid=True,
                reason='test',
                server_time=datetime.now(ZoneInfo('UTC')),
                timezone='UTC',
            )

        monkeypatch.setattr('skytonight.skytonight_scheduler.resolve_schedule', mock_resolve)
        monkeypatch.setattr('skytonight.skytonight_scheduler.time.sleep', lambda _: None)
        # Nothing ever signals readiness: neither the local event nor the shared marker
        monkeypatch.setattr('skytonight.skytonight_scheduler._initial_cache_update_complete', lambda: False)
        monkeypatch.setattr('skytonight.skytonight_scheduler.SKYTONIGHT_CACHE_READY_TIMEOUT_SECONDS', 0)

        sched = SkyTonightScheduler(
            config_loader=lambda: {'location': {'timezone': 'UTC'}, 'skytonight': {'enabled': True}},
            runner=runner,
            cache_ready_event=_TimedOutEvent(),
        )
        sched.start()
        run_event.wait(timeout=5)
        sched.stop()
        assert len(run_calls) >= 1

    def test_already_waited_skips_both_branches(self, monkeypatch):
        """Covers both cache branches being skipped when _cache_ready_waited is already True."""
        self._common_patches(monkeypatch)

        run_event = threading.Event()
        run_calls = []

        def runner():
            run_calls.append('ran')
            run_event.set()
            return {'result': 'ok'}

        cache_event = threading.Event()
        cache_event.set()

        iter_count = [0]

        def mock_resolve(config):
            iter_count[0] += 1
            if iter_count[0] > 5:
                sched.running = False
            return SkyTonightSchedule(
                mode='pre-nautical-night',
                next_run=datetime.now(ZoneInfo('UTC')) + timedelta(hours=4),
                server_time_valid=True,
                reason='test',
                server_time=datetime.now(ZoneInfo('UTC')),
                timezone='UTC',
            )

        monkeypatch.setattr('skytonight.skytonight_scheduler.resolve_schedule', mock_resolve)
        monkeypatch.setattr('skytonight.skytonight_scheduler.time.sleep', lambda _: None)

        sched = SkyTonightScheduler(
            config_loader=lambda: {'location': {'timezone': 'UTC'}, 'skytonight': {'enabled': True}},
            runner=runner,
            cache_ready_event=cache_event,
        )
        sched._cache_ready_waited = True
        sched.start()
        run_event.wait(timeout=5)
        sched.stop()
        assert len(run_calls) >= 1


class TestWaitForInitialCacheReady:
    """Unit tests for the extracted _wait_for_initial_cache_ready helper."""

    def _make_scheduler(self, monkeypatch, cache_ready_event=None, shared_ready=lambda: False):
        # The shared cross-process marker defaults to "not ready", whatever the shared cache file holds
        monkeypatch.setattr('skytonight.skytonight_scheduler._initial_cache_update_complete', shared_ready)
        monkeypatch.setattr('skytonight.skytonight_scheduler.load_scheduler_status', lambda default=None: {})
        monkeypatch.setattr('skytonight.skytonight_scheduler.ensure_skytonight_directories', lambda: None)
        monkeypatch.setattr('skytonight.skytonight_scheduler.load_calculation_results', lambda *_a, **_k: {})
        return SkyTonightScheduler(
            config_loader=lambda: {},
            runner=lambda: {},
            cache_ready_event=cache_ready_event,
        )

    def test_no_event_returns_immediately(self, monkeypatch):
        sched = self._make_scheduler(monkeypatch, cache_ready_event=None)
        sched._wait_for_initial_cache_ready()  # must not block or raise
        assert sched._cache_ready_waited is True

    def test_event_already_set_no_warning(self, monkeypatch):
        event = threading.Event()
        event.set()
        sched = self._make_scheduler(monkeypatch, cache_ready_event=event)
        with patch('skytonight.skytonight_scheduler.logger') as mock_log:
            sched._wait_for_initial_cache_ready()
            mock_log.warning.assert_not_called()
        assert sched._cache_ready_waited is True

    def test_timeout_logs_warning(self, monkeypatch):
        event = threading.Event()  # never set → will time out
        sched = self._make_scheduler(monkeypatch, cache_ready_event=event)
        with patch('skytonight.skytonight_scheduler.SKYTONIGHT_CACHE_READY_TIMEOUT_SECONDS', 0):
            with patch('skytonight.skytonight_scheduler.logger') as mock_log:
                sched._wait_for_initial_cache_ready()
                mock_log.warning.assert_called_once_with(
                    'Cache ready timeout exceeded; proceeding with SkyTonight run anyway.'
                )
        assert sched._cache_ready_waited is True

    def test_event_set_before_call_no_warning(self, monkeypatch):
        event = threading.Event()
        event.set()
        sched = self._make_scheduler(monkeypatch, cache_ready_event=event)
        with patch('skytonight.skytonight_scheduler.logger') as mock_log:
            sched._wait_for_initial_cache_ready()
            mock_log.warning.assert_not_called()
        assert sched._cache_ready_waited is True

    def test_shared_marker_already_set_skips_the_wait(self, monkeypatch):
        """The cache scheduler finished in another worker before this one looked: no wait at all."""
        event = threading.Event()  # this worker's event: never set, its cache scheduler did not start
        sched = self._make_scheduler(monkeypatch, cache_ready_event=event, shared_ready=lambda: True)
        with patch('skytonight.skytonight_scheduler.logger') as mock_log:
            sched._wait_for_initial_cache_ready()
            mock_log.info.assert_not_called()
            mock_log.warning.assert_not_called()

    def test_shared_marker_set_by_another_worker_ends_the_wait(self, monkeypatch):
        """The two-worker case: the cache scheduler runs in the other process and never sets this
        process's event; its shared marker ends the wait instead of the 10-minute timeout."""
        event = threading.Event()  # never set, like the idle CacheScheduler of a worker without the lock
        polls = [0]

        def shared_ready():
            polls[0] += 1
            return polls[0] >= 3  # the first check plus one poll still see "not ready"

        sched = self._make_scheduler(monkeypatch, cache_ready_event=event, shared_ready=shared_ready)
        monkeypatch.setattr('skytonight.skytonight_scheduler.SKYTONIGHT_CACHE_READY_POLL_SECONDS', 0.01)
        with patch('skytonight.skytonight_scheduler.logger') as mock_log:
            started = time.monotonic()
            sched._wait_for_initial_cache_ready()
            elapsed = time.monotonic() - started
            mock_log.warning.assert_not_called()
        assert polls[0] == 3
        assert elapsed < 5  # the timeout is 10 minutes: the marker, not the timeout, ended the wait

    def test_local_event_set_during_the_wait_ends_it(self, monkeypatch):
        """In the single-worker case the in-process event still ends the wait as soon as it is set."""
        event = threading.Event()
        sched = self._make_scheduler(monkeypatch, cache_ready_event=event)
        monkeypatch.setattr('skytonight.skytonight_scheduler.SKYTONIGHT_CACHE_READY_POLL_SECONDS', 0.01)
        timer = threading.Timer(0.05, event.set)
        timer.start()
        try:
            with patch('skytonight.skytonight_scheduler.logger') as mock_log:
                sched._wait_for_initial_cache_ready()
                mock_log.warning.assert_not_called()
        finally:
            timer.cancel()
        assert event.is_set()

    def test_unreadable_shared_marker_counts_as_not_ready(self, monkeypatch):
        """A failure reading the shared cache file never raises out of the scheduler loop."""
        from skytonight import skytonight_scheduler as sched_mod

        def _boom():
            raise OSError('locked')

        monkeypatch.setattr(sched_mod.cache_store, 'is_initial_cache_update_complete', _boom)
        assert sched_mod._initial_cache_update_complete() is False

    def test_marker_from_a_real_second_process_ends_the_wait(self, monkeypatch, tmp_path):
        """End to end across processes: a separate Python process, standing in for the worker that
        runs the cache scheduler, writes the shared marker while this process waits on an event
        nobody will ever set."""
        import subprocess
        import sys
        from pathlib import Path

        from cache import cache_store

        monkeypatch.setattr(cache_store, '_SHARED_CACHE_FILE', str(tmp_path / 'astro_cache.json'))
        monkeypatch.setattr(cache_store, '_SHARED_CACHE_LOCK', str(tmp_path / 'astro_cache.lock'))
        cache_store.set_initial_cache_update_complete(False)  # the cache scheduler took its lock

        from skytonight import skytonight_scheduler as sched_mod

        monkeypatch.setattr(sched_mod, 'load_scheduler_status', lambda default=None: {})
        monkeypatch.setattr(sched_mod, 'ensure_skytonight_directories', lambda: None)
        monkeypatch.setattr(sched_mod, 'load_calculation_results', lambda *_a, **_k: {})
        monkeypatch.setattr(sched_mod, 'SKYTONIGHT_CACHE_READY_POLL_SECONDS', 0.05)
        monkeypatch.setattr(sched_mod, 'SKYTONIGHT_CACHE_READY_TIMEOUT_SECONDS', 120)
        sched = SkyTonightScheduler(config_loader=lambda: {}, runner=lambda: {}, cache_ready_event=threading.Event())

        waiter = threading.Thread(target=sched._wait_for_initial_cache_ready, daemon=True)
        waiter.start()
        assert waiter.is_alive()  # waiting: the marker says the first update is still running

        script = (
            'import sys\n'
            'from cache import cache_store\n'
            'cache_store._SHARED_CACHE_FILE = sys.argv[1]\n'
            'cache_store._SHARED_CACHE_LOCK = sys.argv[2]\n'
            'cache_store.set_initial_cache_update_complete(True)\n'
        )
        backend_dir = Path(__file__).resolve().parents[2] / 'backend'
        env = dict(os.environ, PYTHONPATH=str(backend_dir), DATA_DIR=str(tmp_path / 'data'))
        result = subprocess.run(
            [sys.executable, '-c', script, cache_store._SHARED_CACHE_FILE, cache_store._SHARED_CACHE_LOCK],
            env=env,
            capture_output=True,
            text=True,
            timeout=120,
        )
        assert result.returncode == 0, result.stderr

        waiter.join(timeout=10)
        assert not waiter.is_alive(), 'the wait must end on the other process marker, not on the timeout'


# ---------------------------------------------------------------------------
# Merged from former test_locations_coverage.py (TestSkyTonightPerLocationBranchGaps)
# ---------------------------------------------------------------------------


def test_any_location_missing_results_exception_falls_back_to_default_check(monkeypatch):
    from skytonight import skytonight_scheduler as sched_mod

    def _raise(config):
        raise RuntimeError('config unavailable')

    # The function does `from utils.repo_config import get_scheduler_locations` lazily
    # inside its try block, which re-reads repo_config's current attribute at
    # call time - patch it there to force the except arc.
    from utils import repo_config as _repo_config_mod

    monkeypatch.setattr(_repo_config_mod, 'get_scheduler_locations', _raise)
    monkeypatch.setattr(sched_mod, 'has_calculation_results', lambda *_a, **_k: True)

    assert sched_mod._any_location_missing_results({}) is False


def test_progress_listener_failure_is_best_effort():
    """A calculator that refuses the progress listener does not stop the scheduler."""
    from skytonight import skytonight_scheduler as module

    with patch('skytonight.skytonight_calculator.set_progress_listener', side_effect=RuntimeError('boom')):
        module._set_calculation_progress_listener(lambda *a: None)  # must not raise
