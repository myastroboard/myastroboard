"""Unit tests for backend logging configuration helpers."""

import logging
import os
import re
import subprocess
import sys
import textwrap
from datetime import UTC
from pathlib import Path

import pytest

from utils import logging_config as module

_ConfiguredTzFormatter = module._ConfiguredTzFormatter


class DummyRotatingHandler(logging.Handler):
    """Minimal rotating handler replacement for tests."""

    def __init__(self, *args, **kwargs):
        super().__init__()
        self.args = args
        self.kwargs = kwargs


@pytest.fixture(autouse=True)
def _reset_logging_module_state(monkeypatch):
    module._loggers.clear()
    monkeypatch.setattr(module, "LOG_LEVEL", "INFO")
    monkeypatch.setattr(module, "_file_handler", None)
    yield
    module._loggers.clear()


def test_get_log_level_defaults_to_info_for_unknown_level(monkeypatch):
    monkeypatch.setattr(module, "LOG_LEVEL", "NOT_A_LEVEL")
    assert module._get_log_level() == logging.INFO


def test_setup_logger_without_console_adds_only_file_handler(monkeypatch):
    monkeypatch.setattr(module, "MultiProcessRotatingFileHandler", DummyRotatingHandler)
    monkeypatch.setattr(module.os, "makedirs", lambda *_args, **_kwargs: None)

    logger = module.setup_logger("test.no_console", include_console=False)

    assert logger.name == "test.no_console"
    assert logger.propagate is False
    assert len(logger.handlers) == 1
    assert isinstance(logger.handlers[0], DummyRotatingHandler)


class _BrokenCloseHandler(logging.Handler):
    """A handler whose close() raises, simulating an already-broken file handle."""

    def close(self):
        raise OSError("close failed")


def test_setup_logger_closes_stale_handlers_ignoring_close_errors(monkeypatch):
    """A module reload can re-enter setup_logger for an already-configured stdlib
    logger name (Python caches loggers globally by name); if one of its old
    handlers raises on close, that must not prevent the rest of the
    reconfiguration from completing."""
    monkeypatch.setattr(module, "MultiProcessRotatingFileHandler", DummyRotatingHandler)
    monkeypatch.setattr(module.os, "makedirs", lambda *_args, **_kwargs: None)

    logger = module.setup_logger("test.close_exc", include_console=False)
    logger.addHandler(_BrokenCloseHandler())
    module._loggers.clear()  # simulate losing our own cache without losing the stdlib logger

    reconfigured = module.setup_logger("test.close_exc", include_console=False)

    assert reconfigured is logger
    assert len(reconfigured.handlers) == 1
    assert isinstance(reconfigured.handlers[0], DummyRotatingHandler)


def test_setup_logger_with_console_level_override(monkeypatch):
    monkeypatch.setattr(module, "MultiProcessRotatingFileHandler", DummyRotatingHandler)
    monkeypatch.setattr(module.os, "makedirs", lambda *_args, **_kwargs: None)

    logger = module.setup_logger("test.console", include_console=True, console_level="error")

    assert len(logger.handlers) == 2
    console_handlers = [h for h in logger.handlers if isinstance(h, logging.StreamHandler)]
    assert len(console_handlers) == 1
    assert console_handlers[0].level == logging.ERROR


def test_get_logger_returns_cached_instance(monkeypatch):
    monkeypatch.setattr(module, "MultiProcessRotatingFileHandler", DummyRotatingHandler)
    monkeypatch.setattr(module.os, "makedirs", lambda *_args, **_kwargs: None)

    first = module.setup_logger("test.cached", include_console=False)
    second = module.get_logger("test.cached", include_console=True)

    assert first is second


def test_set_global_log_level_updates_file_handlers(monkeypatch):
    monkeypatch.setattr(module, "MultiProcessRotatingFileHandler", DummyRotatingHandler)
    monkeypatch.setattr(module.os, "makedirs", lambda *_args, **_kwargs: None)

    logger = module.setup_logger("test.level_update", include_console=True)
    module.set_global_log_level("error")

    file_handlers = [h for h in logger.handlers if isinstance(h, DummyRotatingHandler)]
    assert len(file_handlers) == 1
    assert file_handlers[0].level == logging.ERROR
    assert module.get_current_log_level() == "ERROR"


def test_configured_tz_formatter_loads_tz_from_env(monkeypatch):
    """_get_tz() reads the TZ environment variable and returns the matching ZoneInfo."""
    # Reset class state so the lazy loader runs again
    _ConfiguredTzFormatter._cached_tz = None
    _ConfiguredTzFormatter._tz_resolved = False

    monkeypatch.setenv("TZ", "Europe/Paris")

    tz = _ConfiguredTzFormatter._get_tz()
    assert tz is not None
    assert str(tz) == "Europe/Paris"

    # Restore class state so other tests are not affected
    _ConfiguredTzFormatter._cached_tz = None
    _ConfiguredTzFormatter._tz_resolved = False


def test_configured_tz_formatter_falls_back_to_utc_on_invalid_tz(monkeypatch):
    """_get_tz() falls back to UTC when TZ names an invalid timezone."""
    _ConfiguredTzFormatter._cached_tz = None
    _ConfiguredTzFormatter._tz_resolved = False

    monkeypatch.setenv("TZ", "Not/A/Valid/Timezone")

    tz = _ConfiguredTzFormatter._get_tz()
    assert tz is not None

    assert tz == UTC

    _ConfiguredTzFormatter._cached_tz = None
    _ConfiguredTzFormatter._tz_resolved = False


def test_format_time_with_datefmt():
    """formatTime returns strftime-formatted string when datefmt is provided."""
    formatter = _ConfiguredTzFormatter()
    record = logging.LogRecord(
        name="test",
        level=logging.INFO,
        pathname="",
        lineno=0,
        msg="hello",
        args=(),
        exc_info=None,
    )
    result = formatter.formatTime(record, datefmt="%Y/%m/%d")
    # Should be a date string in YYYY/MM/DD format
    assert "/" in result
    assert len(result) == 10


# ---------------------------------------------------------------------------
# Shared, multi-process-safe file handler
# ---------------------------------------------------------------------------

_BACKEND_DIR = Path(__file__).resolve().parents[2] / "backend"


def _make_record(msg="hello"):
    return logging.LogRecord(
        name="test",
        level=logging.WARNING,
        pathname="",
        lineno=0,
        msg=msg,
        args=(),
        exc_info=None,
    )


def test_all_loggers_share_one_file_handler(monkeypatch, tmp_path):
    """Separate handlers on one file would each rotate it on their own, even in a single process."""
    monkeypatch.setattr(module, "LOG_FILE", str(tmp_path / "app.log"))

    first = module.setup_logger("test.shared_a", include_console=False)
    second = module.setup_logger("test.shared_b", include_console=False)

    assert first.handlers[0] is second.handlers[0]
    assert isinstance(first.handlers[0], module.MultiProcessRotatingFileHandler)
    first.handlers[0].close()


def test_reconfiguring_a_logger_keeps_the_shared_file_handler_open(monkeypatch, tmp_path):
    log_path = tmp_path / "app.log"
    monkeypatch.setattr(module, "LOG_FILE", str(log_path))

    other = module.setup_logger("test.keep_open_other", include_console=False)
    module.setup_logger("test.keep_open", include_console=False)
    module._loggers.pop("test.keep_open")
    module.setup_logger("test.keep_open", include_console=False)

    other.warning("still written")
    other.handlers[0].close()
    assert "still written" in log_path.read_text(encoding="utf-8")


def test_set_global_log_level_updates_shared_file_handler(monkeypatch, tmp_path):
    monkeypatch.setattr(module, "LOG_FILE", str(tmp_path / "app.log"))

    logger = module.setup_logger("test.shared_level", include_console=False)
    module.set_global_log_level("error")

    assert logger.handlers[0].level == logging.ERROR
    logger.handlers[0].close()


def test_set_global_log_level_without_file_handler_only_records_level():
    module.set_global_log_level("debug")
    assert module.get_current_log_level() == "DEBUG"


def test_handler_reopens_log_renamed_by_another_writer(tmp_path):
    """Lines must go to the current log file, not a file another process rotated away."""
    log_path = tmp_path / "app.log"
    handler = module.MultiProcessRotatingFileHandler(str(log_path), maxBytes=0, backupCount=0, encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(message)s"))
    try:
        handler.emit(_make_record("before"))
        # Keep a stream open across the rename, as a Linux worker does between writes
        handler.stream = handler._open()
        stale = handler.stream
        if sys.platform == "win32":
            handler._release_stream()  # Windows refuses to rename an open file
        os.replace(log_path, tmp_path / "app.log.1")
        if sys.platform == "win32":
            handler.stream = stale = open(tmp_path / "app.log.1", "a", encoding="utf-8")
        handler.emit(_make_record("after"))
        assert stale.closed
    finally:
        handler.close()

    assert log_path.read_text(encoding="utf-8").splitlines() == ["after"]
    assert (tmp_path / "app.log.1").read_text(encoding="utf-8").splitlines() == ["before"]


def test_handler_drops_stream_when_log_path_is_gone(tmp_path):
    log_path = tmp_path / "app.log"
    handler = module.MultiProcessRotatingFileHandler(str(log_path), encoding="utf-8")
    try:
        handler.stream = open(tmp_path / "elsewhere.log", "a", encoding="utf-8")
        handler._reopen_if_replaced()  # app.log does not exist
        assert handler.stream is None
    finally:
        handler.close()


def test_release_stream_ignores_close_errors(tmp_path):
    handler = module.MultiProcessRotatingFileHandler(str(tmp_path / "app.log"), encoding="utf-8")

    class _BrokenStream:
        def close(self):
            raise OSError("close failed")

    # the test swaps in a fake stream object on purpose
    handler.stream = _BrokenStream()  # pyright: ignore[reportAttributeAccessIssue]
    handler._release_stream()
    assert handler.stream is None
    handler.close()


def test_release_stream_is_noop_when_already_none(tmp_path):
    handler = module.MultiProcessRotatingFileHandler(str(tmp_path / "app.log"), encoding="utf-8")
    assert handler.stream is None  # delay=True: nothing opened yet
    handler._release_stream()  # must be a no-op, not raise
    assert handler.stream is None
    handler.close()


def test_emit_keeps_stream_open_on_non_windows(tmp_path, monkeypatch):
    """The Windows-only close-between-writes step must not fire on other platforms.

    Patches logging_config's own `sys` name (not sys.platform globally) - mutating the
    real sys module's platform would also flip file_lock.interprocess_lock's own
    win32/posix branch, which imports fcntl only under the posix branch and would then
    fail for real on this Windows test machine.
    """
    import types

    handler = module.MultiProcessRotatingFileHandler(str(tmp_path / "app.log"), encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(message)s"))
    monkeypatch.setattr(module, "sys", types.SimpleNamespace(platform="linux"))
    try:
        handler.emit(_make_record("hello"))
        assert handler.stream is not None
    finally:
        handler.close()


def test_rollover_uses_on_disk_size_after_truncation(tmp_path):
    """After "Clear logs" truncates the file, no process may rotate a near-empty file."""
    log_path = tmp_path / "app.log"
    handler = module.MultiProcessRotatingFileHandler(str(log_path), maxBytes=200, backupCount=3, encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(message)s"))
    try:
        handler.stream = handler._open()
        for i in range(5):
            handler.stream.write(f"line {i:02d} " + "x" * 30 + "\n")
        handler.stream.flush()
        assert handler.stream.tell() > 150
        open(log_path, "w").close()  # what clear_logs_api does
        assert not handler.shouldRollover(_make_record("small"))
        handler.emit(_make_record("after clear"))
    finally:
        handler.close()

    assert not (tmp_path / "app.log.1").exists()
    assert log_path.read_text(encoding="utf-8").splitlines() == ["after clear"]


def test_rollover_triggers_when_file_would_exceed_max_bytes(tmp_path):
    log_path = tmp_path / "app.log"
    handler = module.MultiProcessRotatingFileHandler(str(log_path), maxBytes=50, backupCount=2, encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(message)s"))
    try:
        assert handler.shouldRollover(_make_record("x" * 60)) is False  # empty file never rotates
        handler.emit(_make_record("x" * 40))
        handler.emit(_make_record("y" * 40))
    finally:
        handler.close()

    assert log_path.read_text(encoding="utf-8").splitlines() == ["y" * 40]
    assert (tmp_path / "app.log.1").read_text(encoding="utf-8").splitlines() == ["x" * 40]


def test_rollover_disabled_when_max_bytes_is_zero(tmp_path):
    handler = module.MultiProcessRotatingFileHandler(str(tmp_path / "app.log"), maxBytes=0, encoding="utf-8")
    assert handler.shouldRollover(_make_record()) is False
    handler.close()


def test_emit_errors_are_routed_to_handle_error(tmp_path, monkeypatch):
    handler = module.MultiProcessRotatingFileHandler(str(tmp_path / "app.log"), encoding="utf-8")
    handled = []
    monkeypatch.setattr(handler, "handleError", lambda record: handled.append(record))

    def _failing_lock(_path):
        raise OSError("lock unavailable")

    monkeypatch.setattr(module, "interprocess_lock", _failing_lock)

    record = _make_record()
    handler.emit(record)

    assert handled == [record]
    handler.close()


_WRITER_SCRIPT = textwrap.dedent("""
    import logging, sys
    from utils.logging_config import MultiProcessRotatingFileHandler

    log_path, worker, count = sys.argv[1], sys.argv[2], int(sys.argv[3])
    handler = MultiProcessRotatingFileHandler(log_path, maxBytes=2048, backupCount=500, encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(message)s"))
    logger = logging.getLogger("writer")
    logger.propagate = False
    logger.addHandler(handler)
    for i in range(count):
        logger.warning("worker=%s line=%05d %s", worker, i, "x" * 40)
    handler.close()
    """)


@pytest.mark.slow
def test_concurrent_processes_lose_no_lines_and_keep_backups_ordered(tmp_path):
    """Several real OS processes (like gunicorn workers) write and rotate one log file under load."""
    log_path = tmp_path / "app.log"
    workers, lines_per_worker = 4, 300
    env = dict(os.environ, PYTHONPATH=str(_BACKEND_DIR), DATA_DIR=str(tmp_path / "data"))

    procs = [
        subprocess.Popen(
            [sys.executable, "-c", _WRITER_SCRIPT, str(log_path), str(w), str(lines_per_worker)],
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        for w in range(workers)
    ]
    for proc in procs:
        _out, err = proc.communicate(timeout=120)
        assert proc.returncode == 0, err
        assert "Traceback" not in err, err  # handleError() prints logging failures to stderr

    backups = sorted((int(p.name.rsplit(".", 1)[1]), p) for p in tmp_path.glob("app.log.*") if p.suffix != ".lock")
    ordered_newest_first = [log_path] + [p for _num, p in backups]
    contents = [p.read_text(encoding="utf-8").splitlines() for p in reversed(ordered_newest_first)]

    # No line lost or duplicated
    written = [line.rsplit(" ", 1)[0] for lines in contents for line in lines]
    expected = {f"worker={w} line={i:05d}" for w in range(workers) for i in range(lines_per_worker)}
    assert len(written) == len(expected)
    assert set(written) == expected

    # Rotation happened, every file respects the size cap, and backup numbering is
    # monotonic: reading backups from highest number to the live file replays each
    # worker's lines in the order it wrote them.
    assert len(backups) > 1
    for path in ordered_newest_first:
        assert path.stat().st_size <= 2048
    for w in range(workers):
        seq = [int(m.group(1)) for m in (re.match(rf"worker={w} line=(\d+)", s) for s in written) if m]
        assert seq == list(range(lines_per_worker))


# ---------------------------------------------------------------------------
# Time-based retention
# ---------------------------------------------------------------------------

_DAY = 86400


def _stamp(epoch):
    from datetime import datetime

    return datetime.fromtimestamp(epoch, tz=UTC).strftime('%Y-%m-%d %H:%M:%S,000 +0000')


def _line(epoch, message):
    return f"{_stamp(epoch)} - test - WARNING - [f:1] - {message}\n"


@pytest.fixture
def retention_provider(monkeypatch):
    monkeypatch.setattr(module, "_retention_days_provider", None)
    return lambda days: module.set_log_retention_provider(lambda: days)


def test_trim_keeps_recent_records_with_their_continuation_lines(tmp_path):
    import time as _time

    now = _time.time()
    log_path = tmp_path / "app.log"
    log_path.write_text(
        _line(now - 40 * _DAY, "old from 10.0.0.1")
        + "Traceback of the old record\n"
        + _line(now - 5 * _DAY, "recent")
        + "Traceback of the recent record\n"
        + _line(now, "newest"),
        encoding="utf-8",
    )

    changed = module._apply_retention_unlocked(str(log_path), 0, 30, now)

    assert changed == 1
    content = log_path.read_text(encoding="utf-8")
    assert "10.0.0.1" not in content and "old record" not in content
    assert content.startswith(_stamp(now - 5 * _DAY))
    assert "Traceback of the recent record" in content and "newest" in content


def test_expired_backups_are_deleted_and_expired_active_file_is_emptied(tmp_path):
    import time as _time

    now = _time.time()
    log_path = tmp_path / "app.log"
    log_path.write_text(_line(now - 60 * _DAY, "old active"), encoding="utf-8")
    (tmp_path / "app.log.1").write_text(_line(now - 70 * _DAY, "old backup"), encoding="utf-8")
    (tmp_path / "app.log.2").write_text(_line(now - 1 * _DAY, "recent backup"), encoding="utf-8")

    assert module._apply_retention_unlocked(str(log_path), 3, 30, now) == 2

    assert log_path.exists() and log_path.read_text(encoding="utf-8") == ""
    assert not (tmp_path / "app.log.1").exists()
    assert "recent backup" in (tmp_path / "app.log.2").read_text(encoding="utf-8")


def test_file_without_timestamps_falls_back_to_modification_time(tmp_path):
    import time as _time

    now = _time.time()
    old = tmp_path / "app.log.1"
    old.write_text("legacy format line\n", encoding="utf-8")
    os.utime(old, (now - 90 * _DAY, now - 90 * _DAY))
    fresh = tmp_path / "app.log.2"
    fresh.write_text("legacy format line\n", encoding="utf-8")

    module._apply_retention_unlocked(str(tmp_path / "app.log"), 2, 30, now)

    assert not old.exists()
    assert fresh.exists()


def test_unreadable_log_files_are_left_alone(tmp_path, monkeypatch, capsys):
    """A file that cannot be opened, stat-ed or trimmed is skipped (reported on stderr), never fatal."""
    import time as _time

    now = _time.time()
    log_path = tmp_path / "app.log"
    log_path.write_text("legacy format line\n", encoding="utf-8")
    (tmp_path / "app.log.1").write_text("legacy format line\n", encoding="utf-8")

    assert module._oldest_record_time(str(tmp_path / "missing.log")) is None

    def failing_getmtime(path):
        raise OSError("stale handle")

    monkeypatch.setattr(module.os.path, "getmtime", failing_getmtime)
    assert module._trim_log_file(str(log_path), now, is_active=True) is False

    def failing_trim(path, cutoff, is_active):
        raise OSError("read-only file system")

    monkeypatch.setattr(module, "_trim_log_file", failing_trim)
    assert module._apply_retention_unlocked(str(log_path), 1, 30, now) == 0
    assert "could not trim" in capsys.readouterr().err


def test_emit_applies_retention_at_most_once_per_interval(tmp_path, retention_provider):
    import time as _time

    log_path = tmp_path / "app.log"
    log_path.write_text(_line(_time.time() - 40 * _DAY, "expired"), encoding="utf-8")
    retention_provider(30)
    handler = module.MultiProcessRotatingFileHandler(str(log_path), maxBytes=0, backupCount=0, encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(message)s"))
    try:
        handler.emit(_make_record("first"))
        assert log_path.read_text(encoding="utf-8") == "first\n"

        # Not due again until the interval elapsed: an expired line written now survives
        with open(log_path, "a", encoding="utf-8") as handle:
            handle.write(_line(_time.time() - 40 * _DAY, "expired again"))
        handler.emit(_make_record("second"))
        assert "expired again" in log_path.read_text(encoding="utf-8")
    finally:
        handler.close()


def test_retention_disabled_or_broken_provider_leaves_logs_alone(tmp_path, monkeypatch):
    import time as _time

    log_path = tmp_path / "app.log"
    log_path.write_text(_line(_time.time() - 400 * _DAY, "very old"), encoding="utf-8")

    def _broken():
        raise RuntimeError("settings unavailable")

    for provider in (lambda: 0, _broken):
        monkeypatch.setattr(module, "_retention_days_provider", provider)
        handler = module.MultiProcessRotatingFileHandler(str(log_path), maxBytes=0, backupCount=0, encoding="utf-8")
        handler.setFormatter(logging.Formatter("%(message)s"))
        try:
            handler.emit(_make_record("line"))
        finally:
            handler.close()
    assert "very old" in log_path.read_text(encoding="utf-8")


def test_provider_that_logs_does_not_deadlock_the_handler(tmp_path, monkeypatch):
    """The provider runs before the lock is taken, so logging from it re-enters emit() safely."""
    log_path = tmp_path / "app.log"
    handler = module.MultiProcessRotatingFileHandler(str(log_path), maxBytes=0, backupCount=0, encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(message)s"))

    def _logging_provider():
        handler.emit(_make_record("from provider"))
        return 30

    monkeypatch.setattr(module, "_retention_days_provider", _logging_provider)
    try:
        handler.emit(_make_record("outer"))
    finally:
        handler.close()
    assert log_path.read_text(encoding="utf-8").splitlines() == ["from provider", "outer"]


def test_apply_log_retention_uses_the_real_log_file(tmp_path, monkeypatch):
    import time as _time

    log_path = tmp_path / "myastroboard.log"
    log_path.write_text(_line(_time.time() - 10 * _DAY, "ten days old"), encoding="utf-8")
    monkeypatch.setattr(module, "LOG_FILE", str(log_path))

    assert module.apply_log_retention(0) == 0
    assert module.apply_log_retention(30) == 0
    assert module.apply_log_retention(7) == 1
    assert log_path.read_text(encoding="utf-8") == ""


def test_set_log_retention_provider_rearms_the_shared_handler(monkeypatch, tmp_path):
    monkeypatch.setattr(module, "LOG_FILE", str(tmp_path / "shared.log"))
    handler = module._get_file_handler()
    try:
        handler.next_retention_check = 10**12
        module.set_log_retention_provider(lambda: 30)
        assert handler.next_retention_check == 0.0
    finally:
        module.set_log_retention_provider(None)
        handler.close()


# ---------------------------------------------------------------------------
# UI-chosen log levels (provider) and the LOG_LEVEL / CONSOLE_LOG_LEVEL overrides
# ---------------------------------------------------------------------------


@pytest.fixture
def level_state(monkeypatch):
    """Isolated level state: no provider, default console level, no env override."""
    import weakref

    monkeypatch.setattr(module, "MultiProcessRotatingFileHandler", DummyRotatingHandler)
    monkeypatch.setattr(module.os, "makedirs", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(module, "_level_provider", None)
    monkeypatch.setattr(module, "_next_level_refresh", 0.0)
    monkeypatch.setattr(module, "CONSOLE_LOG_LEVEL", "WARNING")
    monkeypatch.setattr(module, "_console_handlers", weakref.WeakSet())
    monkeypatch.delenv("LOG_LEVEL", raising=False)
    monkeypatch.delenv("CONSOLE_LOG_LEVEL", raising=False)


def _console_handler(logger):
    return next(h for h in logger.handlers if isinstance(h, logging.StreamHandler))


def test_set_console_log_level_updates_following_handlers_only(level_state):
    following = module.setup_logger("test.console_follow", include_console=True)
    pinned = module.setup_logger("test.console_pinned", include_console=True, console_level="error")

    module.set_console_log_level("debug")

    assert _console_handler(following).level == logging.DEBUG
    assert _console_handler(pinned).level == logging.ERROR
    assert module.get_current_console_log_level() == "DEBUG"


def test_provider_levels_apply_when_registered(level_state):
    logger = module.setup_logger("test.provider", include_console=True)

    module.set_log_level_provider(lambda: ("DEBUG", "ERROR"))

    assert module.get_current_log_level() == "DEBUG"
    assert module.get_current_console_log_level() == "ERROR"
    assert module._file_handler.level == logging.DEBUG
    assert _console_handler(logger).level == logging.ERROR


def test_environment_variables_override_provider_levels(level_state, monkeypatch):
    monkeypatch.setenv("LOG_LEVEL", "warning")
    monkeypatch.setenv("CONSOLE_LOG_LEVEL", "CRITICAL")

    module.set_log_level_provider(lambda: ("DEBUG", "DEBUG"))

    assert module.get_current_log_level() == "WARNING"
    assert module.get_current_console_log_level() == "CRITICAL"


def test_refresh_is_throttled_unless_forced(level_state):
    levels = {"file": "INFO", "console": "WARNING"}
    module.set_log_level_provider(lambda: (levels["file"], levels["console"]))

    levels.update(file="DEBUG", console="DEBUG")  # saved by another worker
    module.refresh_log_levels()
    assert module.get_current_log_level() == "INFO"

    module.refresh_log_levels(force=True)
    assert module.get_current_log_level() == "DEBUG"
    assert module.get_current_console_log_level() == "DEBUG"


def test_refresh_picks_up_changes_after_the_interval(level_state, monkeypatch):
    levels = {"file": "INFO"}
    module.set_log_level_provider(lambda: (levels["file"], "WARNING"))
    levels["file"] = "ERROR"

    monkeypatch.setattr(module, "_next_level_refresh", 0.0)  # interval elapsed
    module.refresh_log_levels()

    assert module.get_current_log_level() == "ERROR"


def test_broken_or_invalid_provider_keeps_current_levels(level_state):
    def broken():
        raise RuntimeError("settings unreadable")

    module.set_log_level_provider(broken)
    assert (module.get_current_log_level(), module.get_current_console_log_level()) == ("INFO", "WARNING")

    module.set_log_level_provider(lambda: ("LOUD", None))
    assert (module.get_current_log_level(), module.get_current_console_log_level()) == ("INFO", "WARNING")


def test_refresh_without_provider_does_nothing(level_state):
    module.set_global_log_level("error")
    module.refresh_log_levels(force=True)
    assert module.get_current_log_level() == "ERROR"


@pytest.mark.parametrize("value, expected", [("debug", "DEBUG"), (" Info ", "INFO"), ("verbose", None), ("", None)])
def test_env_log_level(monkeypatch, value, expected):
    monkeypatch.setenv("LOG_LEVEL", value)
    assert module.env_log_level("LOG_LEVEL") == expected


def test_no_retention_without_a_provider(monkeypatch):
    monkeypatch.setattr(module, "_retention_days_provider", None)
    assert module._current_retention_days() == 0


# ---------------------------------------------------------------------------
# Coordinates never reach the logs
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (
            "GET /v1/forecast?latitude=48.8566&longitude=2.3522&hourly=x",
            "GET /v1/forecast?latitude=***&longitude=***&hourly=x",
        ),
        ("astro.php?lon=2.352&lat=-48.857&ac=0", "astro.php?lon=***&lat=***&ac=0"),
        ("{'latitude': 48.8566, 'longitude': -2.3522}", "{'latitude': ***, 'longitude': ***}"),
        ('{"lat": "48.8566", "lng": 2.35}', '{"lat": "***", "lng": ***}'),
        ("Latitude = +48.8566", "Latitude = ***"),
        # Whole degrees only give the region; other decimals are not coordinates
        ("TLE lookup lat=48, lon=2", "TLE lookup lat=48, lon=2"),
        ("flat=48.5, elevation: 120.5, version 1.10.2", "flat=48.5, elevation: 120.5, version 1.10.2"),
    ],
)
def test_mask_coordinates(text, expected):
    """A decimal latitude or longitude next to its name is masked; everything else is left as it is."""
    assert module.mask_coordinates(text) == expected


def test_log_lines_and_tracebacks_carry_no_coordinates(monkeypatch, tmp_path):
    """The file handler masks the message and the traceback: a request error quotes its URL in both."""
    log_path = tmp_path / "app.log"
    monkeypatch.setattr(module, "LOG_FILE", str(log_path))
    logger = module.setup_logger("test.coordinates", include_console=False)

    try:
        raise ValueError("Max retries exceeded with url: /v1?latitude=48.8566&longitude=2.3522")
    except ValueError as error:
        logger.exception("Request failed: %s", error)
    logger.handlers[0].close()

    content = log_path.read_text(encoding="utf-8")
    assert "Request failed" in content and "Traceback" in content
    # In the message, in the source line quoted by the traceback, and in the exception itself
    assert content.count("latitude=***&longitude=***") == 3
    assert "48.8566" not in content and "2.3522" not in content


def _formatter():
    return module._ConfiguredTzFormatter('%(levelname)s - %(message)s')


@pytest.mark.parametrize('line_break', [chr(10), chr(13), chr(13) + chr(10), chr(0x85), chr(0x2028), chr(0x2029)])
def test_a_message_is_one_line(line_break):
    """Text quoted in a message cannot write a line that reads as another record."""
    line = _formatter().format(_make_record(f'Unknown name: x{line_break}2099-01-01 00:00:00,000 +0000 - auth - INFO'))
    assert len(line.splitlines()) == 1
    assert line.endswith('2099-01-01 00:00:00,000 +0000 - auth - INFO')


def test_control_and_invisible_characters_are_written_as_escapes():
    """Terminal sequences, text direction marks and lone surrogates: the last ones cannot even be saved."""
    text = ''.join(chr(code) for code in (0x1B, 0x07, 0x202E, 0xD800))
    line = _formatter().format(_make_record(f'a{text}b'))
    backslash = chr(92)
    assert line == f'WARNING - a{backslash}x1b{backslash}x07{backslash}u202e{backslash}ud800b'


def test_ordinary_text_is_written_as_it_is():
    text = f'Astrodex of {chr(0xC9)}meric: 12 items {chr(0x2605)} {chr(0x1F52D)} [C:{chr(92)}data]'
    assert _formatter().format(_make_record(text)) == f'WARNING - {text}'


@pytest.mark.parametrize('character', ['x', chr(10), chr(0xE0001)])
def test_a_long_message_is_cut(character):
    """A record stays small whatever was sent to the server, and tells how long the text was."""
    line = _formatter().format(_make_record(character * 500_000))
    assert len(line) < module.MAX_MESSAGE_LENGTH + 100
    assert line.endswith('[cut, 500000 characters in all]')


def test_a_coordinate_is_masked_when_the_message_is_cut_or_escaped():
    message = f"'latitude'{chr(10)}: 48.8566 " + 'x' * module.MAX_MESSAGE_LENGTH
    line = _formatter().format(_make_record(message))
    assert '48.8566' not in line and '***' in line


def _failed_record(message):
    try:
        raise ValueError(message)
    except ValueError:
        return logging.LogRecord('test', logging.ERROR, __file__, 1, 'Failed', (), sys.exc_info())


def test_the_lines_of_a_traceback_do_not_read_as_records():
    forged = '2099-01-01 00:00:00,000 +0000 - auth - INFO - forged'
    first, *details = _formatter().format(_failed_record(f'x{chr(10)}{forged}{chr(13)}{forged}')).split(chr(10))
    assert first == 'ERROR - Failed'
    assert details[0] == '| Traceback (most recent call last):'
    assert all(line.startswith('| ') for line in details)
    assert not any(chr(13) in line for line in details)
    assert f'| {forged}' in details[-1]


def test_the_stack_of_a_record_is_marked_too():
    record = _make_record('Here')
    record.stack_info = f'Stack (most recent call last):{chr(10)}  File "x.py"'
    assert _formatter().format(record).split(chr(10))[1:] == ['| Stack (most recent call last):', '|   File "x.py"']


def test_a_long_traceback_keeps_its_start_and_its_end():
    text = _formatter().format(_failed_record('x' * 500_000 + 'the end'))
    assert len(text) < 2 * module.MAX_TRACEBACK_LENGTH
    assert '| Traceback (most recent call last):' in text
    assert 'characters left out]' in text
    assert text.endswith('the end')


def test_large_values_do_not_push_the_earlier_records_out(monkeypatch, tmp_path):
    """The log and its backups still hold the first record after many refused values."""
    monkeypatch.setattr(module, 'LOG_FILE', str(tmp_path / 'app.log'))
    monkeypatch.setattr(module, 'LOG_MAX_BYTES', 100_000)
    logger = module.setup_logger('test.large_values', include_console=False)
    logger.warning('Failed sign-in')
    for _ in range(100):
        logger.warning('Refused: %s', 'x' * 200_000)
    logger.handlers[0].close()

    kept = ''.join(path.read_text(encoding='utf-8') for path in tmp_path.glob('app.log*'))
    assert 'Failed sign-in' in kept
    assert kept.count('Refused: ') == 100


def test_console_uses_the_same_masking(monkeypatch, tmp_path):
    """The console (``docker logs``) masks coordinates too."""
    monkeypatch.setattr(module, "LOG_FILE", str(tmp_path / "app.log"))
    logger = module.setup_logger("test.coordinates_console", include_console=True)

    lines = [handler.format(_make_record("lat=48.8566")) for handler in logger.handlers]

    assert len(lines) == 2
    assert all(line.endswith("lat=***") for line in lines)
    logger.handlers[0].close()
