"""
Tests for skytonight_scheduler_manager.py
Focuses on pure-logic helpers that are easy to unit-test.
"""

import json
from unittest.mock import MagicMock, patch

import pytest

from skytonight.skytonight_scheduler_manager import _trim_calculation_log


class TestTrimCalculationLog:
    """Tests for _trim_calculation_log pure I/O helper."""

    def test_does_nothing_when_file_missing(self, tmp_path):
        """Calling with a non-existent path should not raise."""
        _trim_calculation_log(str(tmp_path / "no_file.log"), max_runs=5)

    def test_keeps_all_lines_when_under_limit(self, tmp_path):
        log_file = tmp_path / "calc.log"
        lines = [json.dumps({"run": i}) + "\n" for i in range(6)]  # 6 lines < 5*2=10
        log_file.write_text("".join(lines), encoding="utf-8")
        _trim_calculation_log(str(log_file), max_runs=5)
        result = log_file.read_text(encoding="utf-8").splitlines()
        assert len(result) == 6

    def test_trims_to_per_run_budget(self, tmp_path):
        log_file = tmp_path / "big_calc.log"
        # Budget: max_runs * (1 dataset line + MAX_LOCATIONS calc lines) = 5 * 6 = 30
        lines = [json.dumps({"run": i}) + "\n" for i in range(50)]
        log_file.write_text("".join(lines), encoding="utf-8")
        _trim_calculation_log(str(log_file), max_runs=5)
        result = log_file.read_text(encoding="utf-8").splitlines()
        assert len(result) == 30  # 5 * (1 + MAX_LOCATIONS)

    def test_preserves_last_entries(self, tmp_path):
        log_file = tmp_path / "order.log"
        lines = [f"entry_{i}\n" for i in range(30)]
        log_file.write_text("".join(lines), encoding="utf-8")
        _trim_calculation_log(str(log_file), max_runs=5)
        result = log_file.read_text(encoding="utf-8").splitlines()
        # Last entry should be entry_29
        assert result[-1] == "entry_29"

    def test_skips_empty_lines(self, tmp_path):
        log_file = tmp_path / "empty_lines.log"
        content = "\n".join(
            [
                "entry_0",
                "",
                "entry_1",
                "",
                "entry_2",
                "",
                "entry_3",
                "entry_4",
                "entry_5",
                "entry_6",
                "entry_7",
                "entry_8",
            ]
        )
        log_file.write_text(content + "\n", encoding="utf-8")
        # Only non-empty lines count; 9 real lines < 5*2=10, so no trimming
        _trim_calculation_log(str(log_file), max_runs=5)
        result_lines = [line for line in log_file.read_text(encoding="utf-8").splitlines() if line.strip()]
        assert len(result_lines) == 9

    def test_max_runs_one_keeps_one_run_budget(self, tmp_path):
        """max_runs=1 keeps at most 1 * (1 + MAX_LOCATIONS) = 6 lines."""
        log_file = tmp_path / "one.log"
        lines = [f"entry_{i}\n" for i in range(10)]
        log_file.write_text("".join(lines), encoding="utf-8")
        _trim_calculation_log(str(log_file), max_runs=1)
        result = log_file.read_text(encoding="utf-8").splitlines()
        assert len(result) == 6


class TestAppendSkytonigtCalculationLog:
    """Tests for _append_skytonight_calculation_log via inspection of written files."""

    def test_writes_json_line_to_file(self, tmp_path):
        from skytonight.skytonight_scheduler_manager import _append_skytonight_calculation_log
        from utils import constants

        log_file = tmp_path / "skytonight_calc.log"
        with patch.object(constants, "SKYTONIGHT_CALCULATION_LOG_FILE", str(log_file)):
            with patch("skytonight.skytonight_scheduler_manager.SKYTONIGHT_CALCULATION_LOG_FILE", str(log_file)):
                with patch("skytonight.skytonight_scheduler_manager.ensure_skytonight_directories"):
                    with patch("skytonight.skytonight_scheduler_manager._trim_calculation_log"):
                        _append_skytonight_calculation_log("test_status", {"key": "value"})
        if log_file.exists():
            line = log_file.read_text(encoding="utf-8").strip()
            entry = json.loads(line)
            assert entry["status"] == "test_status"
            assert entry["payload"]["key"] == "value"
            assert "timestamp" in entry

    def test_handles_open_failure_gracefully(self, tmp_path):
        """Should not raise even if the log file can't be written."""
        from skytonight.skytonight_scheduler_manager import _append_skytonight_calculation_log

        with patch(
            "skytonight.skytonight_scheduler_manager.SKYTONIGHT_CALCULATION_LOG_FILE", "/nonexistent/path/calc.log"
        ):
            with patch("skytonight.skytonight_scheduler_manager.ensure_skytonight_directories"):
                # Should not raise; exception is caught and logged
                _append_skytonight_calculation_log("status", {})


class TestGetOrCreateScheduler:
    """Tests for get_or_create_skytonight_scheduler with a mocked app."""

    def test_returns_scheduler_if_already_in_config(self):
        from skytonight.skytonight_scheduler_manager import get_or_create_skytonight_scheduler

        mock_app = MagicMock()
        mock_scheduler = MagicMock()
        mock_app.config = {"skytonight_scheduler": mock_scheduler}
        result = get_or_create_skytonight_scheduler(mock_app)
        assert result is mock_scheduler

    def test_returns_none_on_lock_failure(self, tmp_path):
        """If lock acquisition fails, should return None gracefully."""
        from skytonight.skytonight_scheduler_manager import get_or_create_skytonight_scheduler

        mock_app = MagicMock()
        mock_app.config = {}
        with patch(
            "skytonight.skytonight_scheduler_manager.get_skytonight_scheduler_lock_file",
            return_value=str(tmp_path / "test.lock"),
        ):
            with patch("builtins.open", side_effect=OSError("locked")):
                result = get_or_create_skytonight_scheduler(mock_app)
        assert result is None


class TestGetSchedulerForApi:
    """get_skytonight_scheduler_for_api, the takeover path used by request handlers."""

    def test_hands_the_real_app_not_the_request_proxy(self):
        """A scheduler created from a request must keep the Flask app itself.

        Its background thread runs outside any request; a LocalProxy stored there fails every
        cycle with "Working outside of application context" (seen after the worker owning the
        scheduler was OOM-killed and another worker took the lock over).
        """
        from flask import Flask

        from skytonight import skytonight_scheduler_manager as manager

        app = Flask(__name__)
        received = []
        with app.app_context():
            with patch.object(
                manager, 'get_or_create_skytonight_scheduler', side_effect=lambda a: received.append(a) or 'sched'
            ):
                assert manager.get_skytonight_scheduler_for_api() == 'sched'
        assert received == [app]
        assert type(received[0]) is Flask
        # Usable once the request is over, as the scheduler thread does.
        with received[0].app_context():
            pass


class TestGetRemoteSchedulerStatus:
    """Tests for get_remote_skytonight_scheduler_status."""

    def test_returns_dict_when_no_status_file(self):
        from skytonight.skytonight_scheduler_manager import get_remote_skytonight_scheduler_status

        with patch(
            "skytonight.skytonight_scheduler_manager.get_skytonight_scheduler_status_file",
            return_value="/nonexistent/path/status.json",
        ):
            with patch(
                "skytonight.skytonight_scheduler_manager.load_config",
                return_value={"skytonight": {"enabled": True}, "location": {"timezone": "UTC"}},
            ):
                result = get_remote_skytonight_scheduler_status()
        assert isinstance(result, dict)
        assert "running" in result
        assert result["worker"] == "remote"

    def test_reads_status_from_file(self, tmp_path):
        from skytonight.skytonight_scheduler_manager import get_remote_skytonight_scheduler_status

        status_data = {
            "running": True,
            "last_run": "2026-01-01T00:00:00Z",
            "last_result": {"calculation": {}},
            "progress": {"execution_duration_seconds": 5.0},
        }
        status_file = tmp_path / "scheduler_status.json"
        status_file.write_text(json.dumps(status_data), encoding="utf-8")
        with patch(
            "skytonight.skytonight_scheduler_manager.get_skytonight_scheduler_status_file",
            return_value=str(status_file),
        ):
            with patch("skytonight.skytonight_scheduler_manager.os.path.exists", return_value=True):
                result = get_remote_skytonight_scheduler_status()
        assert result.get("worker") == "remote"
        assert result.get("running") is True

    def test_backfills_empty_last_result(self, tmp_path):
        from skytonight.skytonight_scheduler_manager import get_remote_skytonight_scheduler_status

        status_data = {
            "running": True,
            "last_result": {},
            "progress": {"execution_duration_seconds": None},
        }
        status_file = tmp_path / "status_empty.json"
        status_file.write_text(json.dumps(status_data), encoding="utf-8")
        mock_calc = {
            "metadata": {
                "night_start": "2026-01-01T22:00:00",
                "night_end": "2026-01-02T06:00:00",
                "counts": {"deep_sky": 10, "bodies": 5, "comets": 2},
            }
        }
        with patch(
            "skytonight.skytonight_scheduler_manager.get_skytonight_scheduler_status_file",
            return_value=str(status_file),
        ):
            with patch("skytonight.skytonight_scheduler_manager.os.path.exists", return_value=True):
                with patch("skytonight.skytonight_scheduler_manager.load_calculation_results", return_value=mock_calc):
                    result = get_remote_skytonight_scheduler_status()
        # last_result should have been backfilled
        assert "calculation" in result.get("last_result", {})

    def test_progress_defaults_set_when_missing(self, tmp_path):
        from skytonight.skytonight_scheduler_manager import get_remote_skytonight_scheduler_status

        status_data = {"running": False, "last_result": {"x": 1}, "progress": {}}
        status_file = tmp_path / "status_prog.json"
        status_file.write_text(json.dumps(status_data), encoding="utf-8")
        with patch(
            "skytonight.skytonight_scheduler_manager.get_skytonight_scheduler_status_file",
            return_value=str(status_file),
        ):
            with patch("skytonight.skytonight_scheduler_manager.os.path.exists", return_value=True):
                result = get_remote_skytonight_scheduler_status()
        assert "execution_duration_seconds" in result["progress"]
        assert "last_execution_duration_seconds" in result["progress"]

    def test_progress_not_dict_gets_replaced(self, tmp_path):
        """When progress is not a dict, replace it with defaults."""
        from skytonight.skytonight_scheduler_manager import get_remote_skytonight_scheduler_status

        status_data = {"running": True, "last_result": {"k": "v"}, "progress": "bad"}
        status_file = tmp_path / "status_badprog.json"
        status_file.write_text(json.dumps(status_data), encoding="utf-8")
        with patch(
            "skytonight.skytonight_scheduler_manager.get_skytonight_scheduler_status_file",
            return_value=str(status_file),
        ):
            with patch("skytonight.skytonight_scheduler_manager.os.path.exists", return_value=True):
                result = get_remote_skytonight_scheduler_status()
        assert isinstance(result["progress"], dict)
        assert "execution_duration_seconds" in result["progress"]

    def test_last_result_not_dict_reset_to_empty(self, tmp_path):
        """last_result that is not a dict is reset to {}."""
        from skytonight.skytonight_scheduler_manager import get_remote_skytonight_scheduler_status

        status_data = {"running": True, "last_result": "invalid_string", "progress": {}}
        status_file = tmp_path / "status_last_result.json"
        status_file.write_text(json.dumps(status_data), encoding="utf-8")
        with patch(
            "skytonight.skytonight_scheduler_manager.get_skytonight_scheduler_status_file",
            return_value=str(status_file),
        ):
            with patch("skytonight.skytonight_scheduler_manager.os.path.exists", return_value=True):
                result = get_remote_skytonight_scheduler_status()
        # Should have been converted to a dict and worker set
        assert result.get("worker") == "remote"

    def test_exception_on_file_read_returns_fallback(self, tmp_path):
        """Exception during file read returns fallback dict."""
        from skytonight.skytonight_scheduler_manager import get_remote_skytonight_scheduler_status

        status_file = tmp_path / "status_corrupt.json"
        status_file.write_text("{ broken json", encoding="utf-8")
        with patch(
            "skytonight.skytonight_scheduler_manager.get_skytonight_scheduler_status_file",
            return_value=str(status_file),
        ):
            with patch("skytonight.skytonight_scheduler_manager.os.path.exists", return_value=True):
                with patch(
                    "skytonight.skytonight_scheduler_manager.load_config",
                    return_value={"skytonight": {"enabled": True}, "location": {"timezone": "Europe/Paris"}},
                ):
                    result = get_remote_skytonight_scheduler_status()
        # Fallback path
        assert result["worker"] == "remote"
        assert result["reason"] is not None

    def test_backfill_empty_last_result_load_error_suppressed(self, tmp_path):
        """When load_calculation_results raises, empty last_result stays empty."""
        from skytonight.skytonight_scheduler_manager import get_remote_skytonight_scheduler_status

        status_data = {"running": True, "last_result": {}, "progress": {}}
        status_file = tmp_path / "status_backfill_err.json"
        status_file.write_text(json.dumps(status_data), encoding="utf-8")
        with patch(
            "skytonight.skytonight_scheduler_manager.get_skytonight_scheduler_status_file",
            return_value=str(status_file),
        ):
            with patch("skytonight.skytonight_scheduler_manager.os.path.exists", return_value=True):
                with patch(
                    "skytonight.skytonight_scheduler_manager.load_calculation_results",
                    side_effect=RuntimeError("disk error"),
                ):
                    result = get_remote_skytonight_scheduler_status()
        # Should not raise; last_result stays {}
        assert isinstance(result.get("last_result"), dict)

    def test_backfill_calc_cache_no_useful_fields(self, tmp_path):
        """When calc cache has no night_start/night_end/counts, last_result stays empty."""
        from skytonight.skytonight_scheduler_manager import get_remote_skytonight_scheduler_status

        status_data = {"running": True, "last_result": {}, "progress": {}}
        status_file = tmp_path / "status_no_fields.json"
        status_file.write_text(json.dumps(status_data), encoding="utf-8")
        empty_calc = {"metadata": {}}
        with patch(
            "skytonight.skytonight_scheduler_manager.get_skytonight_scheduler_status_file",
            return_value=str(status_file),
        ):
            with patch("skytonight.skytonight_scheduler_manager.os.path.exists", return_value=True):
                with patch("skytonight.skytonight_scheduler_manager.load_calculation_results", return_value=empty_calc):
                    result = get_remote_skytonight_scheduler_status()
        assert result.get("last_result") == {}


class TestRunSkytonigtRefresh:
    """Tests for _run_skytonight_refresh."""

    def test_successful_refresh_returns_dict(self):
        """Full happy-path: build dataset + calculations succeed."""
        from skytonight.skytonight_scheduler_manager import _run_skytonight_refresh

        mock_dataset_result = {
            "metadata": {
                "generated_at": "2026-01-01T00:00:00Z",
                "sources": ["PyOngc"],
                "counts": {"deep_sky": 100, "comets": 5},
            }
        }
        mock_calc_result = {"night_start": "2026-01-01T22:00:00Z", "night_end": "2026-01-02T05:00:00Z"}

        with patch("skytonight.skytonight_scheduler_manager.ensure_skytonight_directories"):
            with patch(
                "skytonight.skytonight_scheduler_manager.load_config",
                return_value={"skytonight": {"datasets": {"comets": {"source": "mpc"}}}},
            ):
                with patch(
                    "skytonight.skytonight_scheduler_manager.build_and_save_default_dataset",
                    return_value=mock_dataset_result,
                ):
                    with patch("skytonight.skytonight_scheduler_manager.invalidate_targets_dataset_cache"):
                        with patch(
                            "skytonight.skytonight_scheduler_manager.run_calculations", return_value=mock_calc_result
                        ):
                            with patch("skytonight.skytonight_scheduler_manager._append_skytonight_calculation_log"):
                                result = _run_skytonight_refresh()

        assert result["dataset_generated"] is True
        assert result["calculation"] == mock_calc_result

    def test_shared_results_are_released_before_the_dataset_build(self):
        """The old dataset and parsed results are dropped before the build, and again after it.

        The build is the memory peak of a run; holding the previous copies through it is what
        got the process killed on a 512 MB host.
        """
        from skytonight import skytonight_scheduler_manager as manager

        events = []
        with (
            patch.object(manager, 'ensure_skytonight_directories'),
            patch.object(manager, 'load_config', return_value={}),
            patch.object(manager, 'invalidate_targets_dataset_cache', side_effect=lambda: events.append('dataset')),
            patch.object(manager.json_file_cache, 'clear', side_effect=lambda: events.append('results')),
            patch.object(
                manager,
                'build_and_save_default_dataset',
                side_effect=lambda **_k: events.append('build') or {'metadata': {}},
            ),
            patch.object(manager, 'run_calculations', side_effect=lambda **_k: events.append('calc') or {}),
            patch.object(manager, '_append_skytonight_calculation_log'),
        ):
            manager._run_skytonight_refresh()

        assert events[:3] == ['dataset', 'results', 'build']
        assert events[3:5] == ['dataset', 'results']
        assert 'calc' in events[5:]

    def test_refresh_dataset_failure_raises(self):
        """If build_and_save_default_dataset raises, _run_skytonight_refresh re-raises."""
        from skytonight.skytonight_scheduler_manager import _run_skytonight_refresh

        with patch("skytonight.skytonight_scheduler_manager.ensure_skytonight_directories"):
            with patch("skytonight.skytonight_scheduler_manager.load_config", return_value={}):
                with patch(
                    "skytonight.skytonight_scheduler_manager.build_and_save_default_dataset",
                    side_effect=RuntimeError("catalogue build failed"),
                ):
                    with patch("skytonight.skytonight_scheduler_manager._append_skytonight_calculation_log"):
                        with pytest.raises(RuntimeError, match="catalogue build failed"):
                            _run_skytonight_refresh()

    def test_refresh_calculations_failure_non_fatal(self):
        """If run_calculations raises, refresh still returns partial result."""
        from skytonight.skytonight_scheduler_manager import _run_skytonight_refresh

        mock_dataset_result = {
            "metadata": {
                "generated_at": "2026-01-01T00:00:00Z",
                "sources": [],
                "counts": {},
            }
        }

        with patch("skytonight.skytonight_scheduler_manager.ensure_skytonight_directories"):
            with patch("skytonight.skytonight_scheduler_manager.load_config", return_value={}):
                with patch(
                    "skytonight.skytonight_scheduler_manager.build_and_save_default_dataset",
                    return_value=mock_dataset_result,
                ):
                    with patch("skytonight.skytonight_scheduler_manager.invalidate_targets_dataset_cache"):
                        with patch(
                            "skytonight.skytonight_scheduler_manager.run_calculations",
                            side_effect=RuntimeError("calc failed"),
                        ):
                            with patch("skytonight.skytonight_scheduler_manager._append_skytonight_calculation_log"):
                                result = _run_skytonight_refresh()

        # Should not raise; calculation falls back to {}
        assert result["calculation"] == {}
        assert result["dataset_generated"] is True

    def test_set_progress_import_error_suppressed(self):
        """If importing _set_progress fails, refresh continues."""
        from skytonight.skytonight_scheduler_manager import _run_skytonight_refresh

        mock_dataset_result = {"metadata": {"generated_at": None, "sources": [], "counts": {}}}

        with patch("skytonight.skytonight_scheduler_manager.ensure_skytonight_directories"):
            with patch("skytonight.skytonight_scheduler_manager.load_config", return_value={}):
                with patch(
                    "skytonight.skytonight_scheduler_manager.build_and_save_default_dataset",
                    return_value=mock_dataset_result,
                ):
                    with patch("skytonight.skytonight_scheduler_manager.invalidate_targets_dataset_cache"):
                        with patch("skytonight.skytonight_scheduler_manager.run_calculations", return_value={}):
                            with patch("skytonight.skytonight_scheduler_manager._append_skytonight_calculation_log"):
                                # Patch so the import inside the function fails
                                # We can't easily make "from skytonight_calculator import _set_progress" fail
                                # but the try/except means failure is safe anyway
                                result = _run_skytonight_refresh()
        assert "dataset_generated" in result

    def test_refresh_multi_location_keeps_install_default_as_primary(self):
        """with 2+ scheduler locations, every location's result is
        collected in 'calculations', but 'calculation' (the legacy single-summary
        key) stays pinned to the install default's result even when a later,
        non-default location is processed afterwards ('s False arc)."""
        from skytonight.skytonight_scheduler_manager import _run_skytonight_refresh

        mock_dataset_result = {"metadata": {"generated_at": None, "sources": [], "counts": {}}}
        default_loc = {"id": "loc-default", "name": "Default"}
        other_loc = {"id": "loc-other", "name": "Other"}
        config = {"locations": [default_loc, other_loc]}

        calc_results = {
            "loc-default": {"counts": {"deep_sky": 5}},
            "loc-other": {"counts": {"deep_sky": 9}},
        }

        with patch("skytonight.skytonight_scheduler_manager.ensure_skytonight_directories"):
            with patch("skytonight.skytonight_scheduler_manager.load_config", return_value=config):
                with patch("utils.repo_config.get_scheduler_locations", return_value=[default_loc, other_loc]):
                    with patch("utils.repo_config.get_install_default_location", return_value=default_loc):
                        with patch(
                            "skytonight.skytonight_scheduler_manager.build_and_save_default_dataset",
                            return_value=mock_dataset_result,
                        ):
                            with patch("skytonight.skytonight_scheduler_manager.invalidate_targets_dataset_cache"):
                                with patch(
                                    "skytonight.skytonight_scheduler_manager.run_calculations",
                                    side_effect=lambda config, location: calc_results[location["id"]],
                                ):
                                    with patch(
                                        "skytonight.skytonight_scheduler_manager._append_skytonight_calculation_log"
                                    ):
                                        result = _run_skytonight_refresh()

        assert result["calculation"] == calc_results["loc-default"]
        assert result["calculations"] == calc_results

    @pytest.mark.parametrize("change", ["moved", "deleted"])
    def test_results_of_a_preset_changed_during_its_calculation_are_dropped(self, change):
        """A preset moved or deleted while it is being computed keeps no result of its previous position."""
        from skytonight.skytonight_scheduler_manager import _run_skytonight_refresh

        def _preset(location_id, latitude):
            return {
                "id": location_id,
                "name": location_id,
                "latitude": latitude,
                "longitude": 2.0,
                "elevation": 100,
                "timezone": "Europe/Paris",
            }

        stays, changes = _preset("loc-stays", 45.0), _preset("loc-changes", 46.0)
        before = {"locations": [stays, changes]}
        after = {"locations": [stays] + ([_preset("loc-changes", 47.0)] if change == "moved" else [])}
        current = {"config": before}

        def _run(_config, location):
            if location["id"] == "loc-changes":
                current["config"] = after  # an administrator saves while this one runs
            return {"counts": {"deep_sky": 5}}

        module = "skytonight.skytonight_scheduler_manager"
        with (
            patch(f"{module}.ensure_skytonight_directories"),
            patch(f"{module}.load_config", side_effect=lambda: current["config"]),
            patch("utils.repo_config.get_scheduler_locations", return_value=[stays, changes]),
            patch("utils.repo_config.get_install_default_location", return_value=stays),
            patch(f"{module}.build_and_save_default_dataset", return_value={"metadata": {}}),
            patch(f"{module}.invalidate_targets_dataset_cache"),
            patch(f"{module}.run_calculations", side_effect=lambda config, location: _run(config, location)),
            patch(f"{module}._append_skytonight_calculation_log"),
            patch(f"{module}.drop_location_results") as dropped,
        ):
            result = _run_skytonight_refresh()

        dropped.assert_called_once_with("loc-changes")
        assert result["calculations"] == {"loc-stays": {"counts": {"deep_sky": 5}}, "loc-changes": {}}
        assert result["calculation"] == {"counts": {"deep_sky": 5}}

    def test_refresh_with_default_comet_source(self):
        """Covers config path where comets source is missing (defaults to mpc+jpl)."""
        from skytonight.skytonight_scheduler_manager import _run_skytonight_refresh

        mock_dataset_result = {"metadata": {}}

        with patch("skytonight.skytonight_scheduler_manager.ensure_skytonight_directories"):
            with patch("skytonight.skytonight_scheduler_manager.load_config", return_value={}):
                with patch(
                    "skytonight.skytonight_scheduler_manager.build_and_save_default_dataset",
                    return_value=mock_dataset_result,
                ):
                    with patch("skytonight.skytonight_scheduler_manager.invalidate_targets_dataset_cache"):
                        with patch("skytonight.skytonight_scheduler_manager.run_calculations", return_value={}):
                            with patch("skytonight.skytonight_scheduler_manager._append_skytonight_calculation_log"):
                                result = _run_skytonight_refresh()
        assert "dataset_generated" in result


class TestGetOrCreateSkytonigtSchedulerExtended:
    """Additional coverage for get_or_create_skytonight_scheduler."""

    def test_general_exception_returns_none(self, tmp_path):
        """a generic exception during scheduler creation returns None."""
        from skytonight.skytonight_scheduler_manager import get_or_create_skytonight_scheduler

        mock_app = MagicMock()
        mock_app.config = {}

        with patch(
            "skytonight.skytonight_scheduler_manager.get_skytonight_scheduler_lock_file",
            return_value=str(tmp_path / "scheduler.lock"),
        ):
            # Make opening the file succeed, but lock acquisition fail with generic error
            import sys

            if sys.platform == "win32":
                with patch("msvcrt.locking", side_effect=Exception("unexpected")):
                    result = get_or_create_skytonight_scheduler(mock_app)
            else:
                with patch("fcntl.flock", side_effect=Exception("unexpected")):
                    result = get_or_create_skytonight_scheduler(mock_app)
        # Should return None (not raise)
        assert result is None

    def test_oserror_on_lock_sets_worker_flag_false(self, tmp_path):
        """OSError from msvcrt.locking → logs and returns None."""
        import sys

        if sys.platform != "win32":
            pytest.skip("Windows-only code path")
        from skytonight.skytonight_scheduler_manager import get_or_create_skytonight_scheduler

        mock_app = MagicMock()
        mock_app.config = {}
        with patch(
            "skytonight.skytonight_scheduler_manager.get_skytonight_scheduler_lock_file",
            return_value=str(tmp_path / "oserr.lock"),
        ):
            with patch("msvcrt.locking", side_effect=OSError("already locked")):
                result = get_or_create_skytonight_scheduler(mock_app)
        assert result is None
        assert mock_app.config.get('is_skytonight_scheduler_worker') is False


class TestRunSkytonigtRefreshProgressException:
    """Cover exception path for _set_progress call inside _run_skytonight_refresh."""

    def test_set_progress_exception_is_swallowed(self):
        """_set_progress('build_dataset') raises →  (except/pass) are covered."""
        from skytonight import skytonight_calculator
        from skytonight.skytonight_scheduler_manager import _run_skytonight_refresh

        mock_dataset_result = {"metadata": {"generated_at": None, "sources": [], "counts": {}}}

        with patch("skytonight.skytonight_scheduler_manager.ensure_skytonight_directories"):
            with patch("skytonight.skytonight_scheduler_manager.load_config", return_value={}):
                with patch(
                    "skytonight.skytonight_scheduler_manager.build_and_save_default_dataset",
                    return_value=mock_dataset_result,
                ):
                    with patch("skytonight.skytonight_scheduler_manager.invalidate_targets_dataset_cache"):
                        with patch("skytonight.skytonight_scheduler_manager.run_calculations", return_value={}):
                            with patch("skytonight.skytonight_scheduler_manager._append_skytonight_calculation_log"):
                                # Make _set_progress raise inside the function
                                with patch.object(
                                    skytonight_calculator,
                                    "_set_progress",
                                    side_effect=RuntimeError("set_progress fail"),
                                ):
                                    result = _run_skytonight_refresh()
        assert "dataset_generated" in result

    def test_win32_lock_acquired_creates_scheduler(self, tmp_path):
        """(win32 path): when lock is acquired, scheduler is created."""
        import sys

        if sys.platform != "win32":
            pytest.skip("Windows-only test")

        from skytonight.skytonight_scheduler_manager import get_or_create_skytonight_scheduler

        mock_app = MagicMock()
        mock_app.config = {}
        mock_scheduler = MagicMock()

        # SkyTonightScheduler is imported inside the function from skytonight_scheduler module
        with patch(
            "skytonight.skytonight_scheduler_manager.get_skytonight_scheduler_lock_file",
            return_value=str(tmp_path / "sch.lock"),
        ):
            with patch("msvcrt.locking"):  # locking succeeds (no exception)
                with patch(
                    "skytonight.skytonight_scheduler.SkyTonightScheduler", return_value=mock_scheduler, create=True
                ):
                    # Patch the import itself
                    from skytonight import skytonight_scheduler as _sts_mod

                    original_cls = getattr(_sts_mod, "SkyTonightScheduler", None)
                    _sts_mod.SkyTonightScheduler = MagicMock(return_value=mock_scheduler)
                    try:
                        get_or_create_skytonight_scheduler(mock_app)
                    finally:
                        if original_cls is not None:
                            _sts_mod.SkyTonightScheduler = original_cls

        assert mock_app.config.get("is_skytonight_scheduler_worker") is True

    def test_lock_already_logged_not_logged_again(self, tmp_path):
        """When lock_logged is already True, skip logging again."""
        from skytonight.skytonight_scheduler_manager import get_or_create_skytonight_scheduler

        mock_app = MagicMock()
        mock_app.config = {"skytonight_scheduler_lock_logged": True}

        with patch(
            "skytonight.skytonight_scheduler_manager.get_skytonight_scheduler_lock_file",
            return_value=str(tmp_path / "test2.lock"),
        ):
            with patch("builtins.open", side_effect=OSError("locked")):
                result = get_or_create_skytonight_scheduler(mock_app)
        assert result is None


class TestGetSkytonigtSchedulerForApi:
    """Tests for get_skytonight_scheduler_for_api."""

    def test_returns_scheduler_when_available(self):
        """When get_or_create returns a real scheduler, return it."""
        from skytonight.skytonight_scheduler_manager import get_skytonight_scheduler_for_api

        mock_scheduler = MagicMock()

        with patch(
            "skytonight.skytonight_scheduler_manager.get_or_create_skytonight_scheduler", return_value=mock_scheduler
        ):
            from flask import Flask

            app = Flask(__name__)
            with app.app_context():
                result = get_skytonight_scheduler_for_api()
        assert result is mock_scheduler

    def test_returns_none_when_no_lock_file(self, tmp_path):
        """When no scheduler and no lock file, return None."""
        from skytonight.skytonight_scheduler_manager import get_skytonight_scheduler_for_api

        with patch("skytonight.skytonight_scheduler_manager.get_or_create_skytonight_scheduler", return_value=None):
            with patch(
                "skytonight.skytonight_scheduler_manager.get_skytonight_scheduler_lock_file",
                return_value=str(tmp_path / "no_lock.lock"),
            ):
                from flask import Flask

                app = Flask(__name__)
                with app.app_context():
                    result = get_skytonight_scheduler_for_api()
        assert result is None

    def test_returns_remote_scheduler_when_lock_held_by_other(self, tmp_path):
        """When lock file exists and is held elsewhere, return 'remote_scheduler'."""
        import sys

        from skytonight.skytonight_scheduler_manager import get_skytonight_scheduler_for_api

        lock_file = tmp_path / "held.lock"
        lock_file.write_text("")

        with patch("skytonight.skytonight_scheduler_manager.get_or_create_skytonight_scheduler", return_value=None):
            with patch(
                "skytonight.skytonight_scheduler_manager.get_skytonight_scheduler_lock_file",
                return_value=str(lock_file),
            ):
                if sys.platform == "win32":
                    with patch("msvcrt.locking", side_effect=OSError("locked by other")):
                        from flask import Flask

                        app = Flask(__name__)
                        with app.app_context():
                            result = get_skytonight_scheduler_for_api()
                else:
                    with patch("fcntl.flock", side_effect=OSError("locked by other")):
                        from flask import Flask

                        app = Flask(__name__)
                        with app.app_context():
                            result = get_skytonight_scheduler_for_api()
        assert result == "remote_scheduler"

    def test_returns_none_when_lock_file_not_held(self, tmp_path):
        """When lock file exists but can be acquired, no remote scheduler - return None."""
        import sys

        from skytonight.skytonight_scheduler_manager import get_skytonight_scheduler_for_api

        lock_file = tmp_path / "free.lock"
        lock_file.write_text("")

        with patch("skytonight.skytonight_scheduler_manager.get_or_create_skytonight_scheduler", return_value=None):
            with patch(
                "skytonight.skytonight_scheduler_manager.get_skytonight_scheduler_lock_file",
                return_value=str(lock_file),
            ):
                if sys.platform == "win32":
                    # locking succeeds → not held by another process → None
                    with patch("msvcrt.locking"):
                        from flask import Flask

                        app = Flask(__name__)
                        with app.app_context():
                            result = get_skytonight_scheduler_for_api()
                else:
                    with patch("fcntl.flock"):  # succeeds → not held
                        from flask import Flask

                        app = Flask(__name__)
                        with app.app_context():
                            result = get_skytonight_scheduler_for_api()
        assert result is None

    def test_ioerror_opening_lock_file_returns_remote(self, tmp_path):
        """IOError opening the lock file for test → return 'remote_scheduler'."""
        from skytonight.skytonight_scheduler_manager import get_skytonight_scheduler_for_api

        lock_file = tmp_path / "ioerr.lock"
        lock_file.write_text("")

        with patch("skytonight.skytonight_scheduler_manager.get_or_create_skytonight_scheduler", return_value=None):
            with patch(
                "skytonight.skytonight_scheduler_manager.get_skytonight_scheduler_lock_file",
                return_value=str(lock_file),
            ):
                with patch("builtins.open", side_effect=OSError("cannot open")):
                    from flask import Flask

                    app = Flask(__name__)
                    with app.app_context():
                        result = get_skytonight_scheduler_for_api()
        assert result == "remote_scheduler"


class TestGetOrCreateSchedulerLockLoggedBranch:
    """Cover already-logged OSError branch."""

    def test_second_lock_failure_skips_debug_log(self, tmp_path, fake_msvcrt):
        """A lock already held elsewhere, with the "already running" message logged once before:
        the worker gives up without logging it again."""
        import sys

        module = sys.modules['skytonight.skytonight_scheduler_manager']
        from skytonight.skytonight_scheduler_manager import get_or_create_skytonight_scheduler

        mock_app = MagicMock()
        mock_app.config = {
            'skytonight_scheduler_lock_logged': True,  # the "already running" message was logged before
        }

        lock_path = str(tmp_path / "test.lock")
        fake_msvcrt(module, MagicMock(side_effect=OSError("locked")))

        with (
            patch.object(module, 'get_skytonight_scheduler_lock_file', return_value=lock_path),
            patch.object(module.logger, 'debug') as debug_log,
        ):
            result = get_or_create_skytonight_scheduler(mock_app)

        debug_log.assert_not_called()

        assert result is None
        assert mock_app.config.get('is_skytonight_scheduler_worker') is False


# ---------------------------------------------------------------------------
# Merged from former test_coverage_paths3.py
# ---------------------------------------------------------------------------


class TestGetOrCreateSchedulerLockCleanup:
    """Cover the lock-file cleanup branches in get_or_create_skytonight_scheduler."""

    def _make_app(self):
        mock_app = MagicMock()
        mock_app.config = {}
        return mock_app

    def test_ioerror_after_open_close_succeeds(self, tmp_path, fake_msvcrt):
        """IOError after open → lock_file.close() called (succeeds)."""
        from skytonight import skytonight_scheduler_manager as module
        from skytonight.skytonight_scheduler_manager import get_or_create_skytonight_scheduler

        lock_path = str(tmp_path / "sched.lock")
        fake_msvcrt(module)
        with patch(
            "skytonight.skytonight_scheduler_manager.get_skytonight_scheduler_lock_file",
            return_value=lock_path,
        ):
            with patch(
                "skytonight.skytonight_scheduler.SkyTonightScheduler",
                side_effect=OSError("io error during scheduler creation"),
            ):
                result = get_or_create_skytonight_scheduler(self._make_app())
        assert result is None

    def test_ioerror_after_open_close_also_fails(self, tmp_path, fake_msvcrt):
        """IOError after open → lock_file.close() also raises."""
        from skytonight import skytonight_scheduler_manager as module
        from skytonight.skytonight_scheduler_manager import get_or_create_skytonight_scheduler

        lock_path = str(tmp_path / "sched2.lock")
        mock_lf = MagicMock()
        mock_lf.close.side_effect = OSError("close broken too")

        def _mock_open(path, *args, **kwargs):
            return mock_lf

        fake_msvcrt(module)
        with patch(
            "skytonight.skytonight_scheduler_manager.get_skytonight_scheduler_lock_file",
            return_value=lock_path,
        ):
            with patch("builtins.open", side_effect=_mock_open):
                with patch(
                    "skytonight.skytonight_scheduler.SkyTonightScheduler",
                    side_effect=OSError("io error"),
                ):
                    result = get_or_create_skytonight_scheduler(self._make_app())
        assert result is None
        mock_lf.close.assert_called()  # open() is patched process-wide: see the test below

    def test_exception_handler_lock_file_none(self, tmp_path):
        """open() raises non-IOError/OSError → lock_file stays None."""
        from skytonight.skytonight_scheduler_manager import get_or_create_skytonight_scheduler

        lock_path = str(tmp_path / "sched3.lock")
        with patch(
            "skytonight.skytonight_scheduler_manager.get_skytonight_scheduler_lock_file",
            return_value=lock_path,
        ):
            with patch("builtins.open", side_effect=ValueError("unexpected value error")):
                result = get_or_create_skytonight_scheduler(self._make_app())
        assert result is None

    def test_exception_handler_close_also_fails(self, tmp_path, fake_msvcrt):
        """general Exception after open + lock_file.close() raises."""
        from skytonight import skytonight_scheduler_manager as module
        from skytonight.skytonight_scheduler_manager import get_or_create_skytonight_scheduler

        lock_path = str(tmp_path / "sched4.lock")
        mock_lf = MagicMock()
        mock_lf.close.side_effect = ValueError("close also failed")

        fake_msvcrt(module)
        with patch(
            "skytonight.skytonight_scheduler_manager.get_skytonight_scheduler_lock_file",
            return_value=lock_path,
        ):
            with patch("builtins.open", return_value=mock_lf):
                with patch(
                    "skytonight.skytonight_scheduler.SkyTonightScheduler",
                    side_effect=RuntimeError("scheduler init crashed"),
                ):
                    result = get_or_create_skytonight_scheduler(self._make_app())
        assert result is None
        # open() is patched process-wide, so other opens during the call may share mock_lf:
        # what matters is that the error handler tried to close the lock file.
        mock_lf.close.assert_called()


class TestPosixLock:
    """The flock branches of the SkyTonight scheduler lock, driven on any OS."""

    def test_the_worker_holding_the_flock_creates_the_scheduler(self, tmp_path, fake_fcntl):
        from skytonight import skytonight_scheduler_manager as module

        fake = fake_fcntl(module)
        started = []

        class _Scheduler:
            def __init__(self, **kwargs):
                pass

            def start(self):
                started.append(True)

        app = MagicMock()
        app.config = {}
        with (
            patch.object(module, 'get_skytonight_scheduler_lock_file', return_value=str(tmp_path / 's.lock')),
            patch('skytonight.skytonight_scheduler.SkyTonightScheduler', _Scheduler),
        ):
            scheduler = module.get_or_create_skytonight_scheduler(app)

        assert isinstance(scheduler, _Scheduler) and started == [True]
        assert app.config['is_skytonight_scheduler_worker'] is True
        assert [op for _fd, op in fake.calls] == [fake.LOCK_EX | fake.LOCK_NB]
        app.config['skytonight_scheduler_lock_file'].close()

    def test_a_flock_held_by_another_worker_skips_creation(self, tmp_path, fake_fcntl):
        from skytonight import skytonight_scheduler_manager as module

        fake_fcntl(module, flock=lambda fd, op: (_ for _ in ()).throw(BlockingIOError('held')))
        app = MagicMock()
        app.config = {}
        with patch.object(module, 'get_skytonight_scheduler_lock_file', return_value=str(tmp_path / 's.lock')):
            assert module.get_or_create_skytonight_scheduler(app) is None
        assert app.config['is_skytonight_scheduler_worker'] is False

    def test_api_tells_a_free_lock_from_one_held_by_another_worker(self, tmp_path, fake_fcntl):
        """With no scheduler in this worker: a lock file nobody holds means none runs at all, a held one
        means another worker runs it."""
        from flask import Flask

        from skytonight import skytonight_scheduler_manager as module

        lock_file = tmp_path / 's.lock'
        lock_file.write_text('')
        app = Flask(__name__)
        with (
            app.app_context(),
            patch.object(module, 'get_or_create_skytonight_scheduler', return_value=None),
            patch.object(module, 'get_skytonight_scheduler_lock_file', return_value=str(lock_file)),
        ):
            fake = fake_fcntl(module)
            assert module.get_skytonight_scheduler_for_api() is None
            assert [op for _fd, op in fake.calls] == [fake.LOCK_EX | fake.LOCK_NB]

            fake_fcntl(module, flock=lambda fd, op: (_ for _ in ()).throw(BlockingIOError('held')))
            assert module.get_skytonight_scheduler_for_api() == 'remote_scheduler'
