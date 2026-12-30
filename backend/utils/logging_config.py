"""
Centralized logging configuration for MyAstroBoard backend
Provides consistent logging setup across all modules with configurable log levels
"""

import logging
import os
import re
import sys
import time
import weakref
from collections.abc import Callable
from datetime import UTC, datetime
from logging.handlers import RotatingFileHandler
from typing import Any

from utils.constants import LOG_BACKUP_COUNT, LOG_FILE, LOG_MAX_BYTES
from utils.file_lock import interprocess_lock

# Global logger registry to prevent duplicate handlers
_loggers = {}

# The single file handler shared by every logger of this process (created lazily)
_file_handler: MultiProcessRotatingFileHandler | None = None

# Console handlers following CONSOLE_LOG_LEVEL (those created without an explicit level)
_console_handlers: weakref.WeakSet[logging.Handler] = weakref.WeakSet()

VALID_LOG_LEVELS = ('DEBUG', 'INFO', 'WARNING', 'ERROR', 'CRITICAL')

# Current levels of the file and console output. They start from the LOG_LEVEL and
# CONSOLE_LOG_LEVEL environment variables; without them, the levels chosen in the UI
# (app settings) apply, read through a provider registered by the app at startup -
# utils.app_settings imports this module, so it cannot be imported here. A set
# environment variable always wins, so existing docker-compose files keep working.
LOG_LEVEL = os.environ.get('LOG_LEVEL', 'INFO').upper()
CONSOLE_LOG_LEVEL = os.environ.get('CONSOLE_LOG_LEVEL', 'WARNING').upper()

# Each gunicorn worker is its own process: one that did not save the new levels picks
# them up on its next refresh (at most this often, from request handling).
LOG_LEVEL_REFRESH_INTERVAL_SECONDS = 5
_level_provider: Callable[[], tuple[Any, ...]] | None = None
_next_level_refresh = 0.0

# Time-based retention on top of the size-based rotation: log lines contain usernames
# and IP addresses (personal data), so they should not outlive a configured number of
# days. The number comes from a provider (app settings) registered by the app at
# startup - utils.app_settings imports this module, so it cannot be imported here.
# Checked at most once a day per process, to keep log writes cheap.
LOG_RETENTION_CHECK_INTERVAL_SECONDS = 24 * 3600
_retention_days_provider: Callable[[], int] | None = None

# Leading timestamp written by _ConfiguredTzFormatter: "2026-09-27 17:20:22,646 +0000"
_TIMESTAMP_LENGTH = len('2026-09-27 17:20:22,646 +0000')
_TIMESTAMP_FORMAT = '%Y-%m-%d %H:%M:%S,%f %z'
# Bytes read from the head of a log file to find its oldest record
_HEAD_BYTES = 64 * 1024

# A decimal coordinate next to its name: a URL parameter (latitude=48.85, lon=2.35) or a
# printed dict ('longitude': 2.35). Whole degrees stay: they only give the region.
_COORDINATE_PATTERN = re.compile(
    r"\b(?P<name>lat(?:itude)?|lon(?:gitude)?|lng)(?P<separator>['\"]?\s*[=:]\s*['\"]?)[+-]?\d+\.\d+", re.IGNORECASE
)


# Longest message, and longest traceback, kept in a record. Both can quote a value sent to the server:
# kept whole, a few of them would make the log rotate and take the place of the records before.
MAX_MESSAGE_LENGTH = 2000
MAX_TRACEBACK_LENGTH = 20_000

# In front of each line that belongs to the record above it
_DETAIL_PREFIX = '| '


def mask_coordinates(text: str) -> str:
    """``text`` with every decimal latitude and longitude replaced by ``***``."""
    return _COORDINATE_PATTERN.sub(r'\g<name>\g<separator>***', text)


def _escape_unprintable(text: str) -> str:
    """``text`` with line breaks, control and invisible characters written as escapes."""
    if text.isprintable():
        return text
    return ''.join(
        character if character.isprintable() else character.encode('unicode_escape').decode('ascii')
        for character in text
    )


def _message_line(message: str) -> str:
    """A log message as it is written: on one line, without coordinates, cut when it is very long."""
    # Cut first: the rest of the work does not depend on the length of what was sent
    line = _escape_unprintable(mask_coordinates(message[:MAX_MESSAGE_LENGTH]))
    if len(message) > MAX_MESSAGE_LENGTH or len(line) > MAX_MESSAGE_LENGTH:
        return f'{line[:MAX_MESSAGE_LENGTH]} [cut, {len(message)} characters in all]'
    return line


def _detail_lines(text: str) -> str:
    """A traceback as it is written below its record: each line marked, so that none reads as a record."""
    if len(text) > MAX_TRACEBACK_LENGTH:
        # The start tells where the error comes from, the end what it is
        half = MAX_TRACEBACK_LENGTH // 2
        left_out = len(text) - 2 * half
        text = f'{text[:half]}\n[{left_out} characters left out]\n{text[-half:]}'
    return '\n'.join(_DETAIL_PREFIX + _escape_unprintable(line) for line in mask_coordinates(text).split('\n'))


class _ConfiguredTzFormatter(logging.Formatter):
    """Formatter that timestamps log records using the TZ environment variable.

    The timezone is resolved lazily on the first log record and cached for the
    lifetime of the process. Falls back to UTC if TZ is unset or invalid.
    The UTC offset is always appended to the timestamp so records are
    unambiguous without cross-referencing the container configuration.

    A record is one line, then its traceback if any, whose lines start with ``| ``: a
    message can quote text sent to the server, which must not be able to write a line
    that reads as another record, nor to fill the log.

    Neither ever carries the exact position of an observing site: a failed request
    quotes its URL in the exception, and logs are meant to be attached to issue reports.
    """

    _cached_tz = None
    _tz_resolved = False

    @classmethod
    def _get_tz(cls):
        if cls._tz_resolved:
            return cls._cached_tz
        cls._tz_resolved = True
        try:
            from zoneinfo import ZoneInfo

            tz_name = os.environ.get('TZ', 'UTC')
            cls._cached_tz = ZoneInfo(tz_name)
        except Exception:
            cls._cached_tz = UTC
        return cls._cached_tz

    def formatTime(self, record: logging.LogRecord, datefmt: str | None = None):
        dt = datetime.fromtimestamp(record.created, tz=self._get_tz())
        if datefmt:
            return dt.strftime(datefmt)
        return dt.strftime('%Y-%m-%d %H:%M:%S') + f',{int(record.msecs):03d}' + dt.strftime(' %z')

    def formatMessage(self, record: logging.LogRecord) -> str:
        record.message = _message_line(record.message)
        return super().formatMessage(record)

    def formatException(self, ei: Any) -> str:
        return _detail_lines(super().formatException(ei))

    def formatStack(self, stack_info: str) -> str:
        return _detail_lines(super().formatStack(stack_info))


class MultiProcessRotatingFileHandler(RotatingFileHandler):
    """RotatingFileHandler that is safe when several processes share one log file.

    The stdlib handler assumes it is the only writer: each instance decides on
    its own when to rotate (from its own view of the file size) and keeps
    writing to its open descriptor after another writer has renamed the file
    away. Under several gunicorn workers that silently sends lines into the
    rotated backups and produces out-of-order backup numbering.

    This subclass serializes every write and rotation across processes with a
    lock file next to the log, reopens the log when another process has
    replaced it, and decides on rotation from the file's real on-disk size.
    On Windows the file is also closed between writes, since another process
    cannot rename a file that is held open there.
    """

    def __init__(self, filename: str, maxBytes: int = 0, backupCount: int = 0, encoding: str | None = None):
        super().__init__(filename, maxBytes=maxBytes, backupCount=backupCount, encoding=encoding, delay=True)
        self.lock_path = self.baseFilename + ".lock"
        self.next_retention_check = 0.0

    def _reopen_if_replaced(self):
        """Drop the open stream when the path no longer points at the file it writes to."""
        if self.stream is None:
            return
        try:
            on_disk = os.stat(self.baseFilename)
            current = os.fstat(self.stream.fileno())
            replaced = (on_disk.st_dev, on_disk.st_ino) != (current.st_dev, current.st_ino)
        except OSError:
            replaced = True  # renamed away or deleted by another process
        if replaced:
            self._release_stream()

    def _release_stream(self):
        """Close the stream without marking the handler closed; the next emit reopens it."""
        stream = self.stream
        if stream is None:
            return
        self.stream = None
        try:
            stream.close()
        except OSError:
            pass  # Best-effort close; the stream is being abandoned anyway

    def shouldRollover(self, record: logging.LogRecord):
        """Rotate based on the real file size, not this process's stream position.

        Another process may have written to, rotated or truncated the file
        (e.g. "Clear logs"), so the stream's own tell() is not trustworthy.
        """
        if self.maxBytes <= 0:
            return False
        if self.stream is None:
            self.stream = self._open()
        size = os.fstat(self.stream.fileno()).st_size
        if size == 0:
            return False
        msg = f"{self.format(record)}\n"
        return size + len(msg.encode(self.encoding or "utf-8")) >= self.maxBytes

    def _due_retention_days(self) -> int:
        """Retention in days when the daily pass is due, else 0.

        Called *before* taking the lock: the provider reads app settings, which may log,
        and a log call re-entering emit() while this process holds the (non-reentrant)
        lock would deadlock. The check time is bumped first, so that nested call skips it.
        """
        now = time.time()
        if now < self.next_retention_check:
            return 0
        self.next_retention_check = now + LOG_RETENTION_CHECK_INTERVAL_SECONDS
        return _current_retention_days()

    def emit(self, record: logging.LogRecord):
        try:
            retention_days = self._due_retention_days()
            with interprocess_lock(self.lock_path):
                if retention_days > 0:
                    _apply_retention_unlocked(self.baseFilename, self.backupCount, retention_days, time.time())
                self._reopen_if_replaced()
                super().emit(record)
                if sys.platform == "win32" and self.stream is not None:
                    # Windows refuses to rename a file another process holds open,
                    # so release it between writes to let any worker rotate it.
                    self._release_stream()
        except Exception:
            self.handleError(record)


def _record_time(line: bytes) -> float | None:
    """Epoch time of a log line that starts a record, None for continuation lines."""
    try:
        stamp = line[:_TIMESTAMP_LENGTH].decode('ascii')
        return datetime.strptime(stamp, _TIMESTAMP_FORMAT).timestamp()
    except UnicodeDecodeError, ValueError:
        return None


def _oldest_record_time(path: str) -> float | None:
    """Time of the first timestamped line in ``path``, None when absent or unreadable."""
    try:
        with open(path, 'rb') as handle:
            head = handle.read(_HEAD_BYTES)
    except OSError:
        return None
    for line in head.splitlines():
        stamp = _record_time(line)
        if stamp is not None:
            return stamp
    return None


def _trim_log_file(path: str, cutoff: float, is_active: bool) -> bool:
    """Drop the records of ``path`` older than ``cutoff``; return True when the file changed.

    A backup with nothing left to keep is deleted; the active file is emptied instead,
    so writers keep a stable path. A traceback belongs to the record above it, so the
    cut is made at the first *timestamped* line recent enough to keep.
    """
    data = b''
    oldest = _oldest_record_time(path)
    if oldest is None:
        # Unknown format: fall back to the last write time for the whole file
        try:
            expired = os.path.getmtime(path) < cutoff
        except OSError:
            return False
        if not expired:
            return False
        keep_from = None
    elif oldest >= cutoff:
        return False
    else:
        with open(path, 'rb') as handle:
            data = handle.read()
        keep_from = None
        offset = 0
        for line in data.splitlines(keepends=True):
            stamp = _record_time(line)
            if stamp is not None and stamp >= cutoff:
                keep_from = offset
                break
            offset += len(line)

    if keep_from is None:
        if is_active:
            open(path, 'wb').close()
        else:
            os.remove(path)
        return True

    tmp_path = path + '.retention.tmp'
    with open(tmp_path, 'wb') as handle:
        handle.write(data[keep_from:])
    os.replace(tmp_path, path)
    return True


def _apply_retention_unlocked(base_path: str, backup_count: int, days: int, now: float) -> int:
    """Trim the log and its rotated backups to ``days``; return how many files changed."""
    cutoff = now - days * 86400
    changed = 0
    paths = [(base_path, True)] + [(f"{base_path}.{index}", False) for index in range(1, backup_count + 1)]
    for path, is_active in paths:
        if not os.path.exists(path):
            continue
        try:
            if _trim_log_file(path, cutoff, is_active):
                changed += 1
        except OSError as error:
            sys.stderr.write(f"Log retention: could not trim {path}: {error}\n")
    return changed


def _current_retention_days() -> int:
    if _retention_days_provider is None:
        return 0
    try:
        return max(0, int(_retention_days_provider()))
    except Exception:
        return 0  # a broken provider must never break logging


def set_log_retention_provider(provider: Callable[[], int] | None) -> None:
    """Register the callable returning the retention in days (0 = size-based rotation only)."""
    global _retention_days_provider
    _retention_days_provider = provider
    if _file_handler is not None:
        _file_handler.next_retention_check = 0.0


def apply_log_retention(days: int | None = None) -> int:
    """Apply the retention now (e.g. right after the setting changed); return how many files changed."""
    days = _current_retention_days() if days is None else max(0, int(days))
    if days <= 0:
        return 0
    base_path = os.path.abspath(LOG_FILE)  # same path, hence same lock, as the file handler
    with interprocess_lock(base_path + '.lock'):
        return _apply_retention_unlocked(base_path, LOG_BACKUP_COUNT, days, time.time())


def _get_file_handler() -> logging.Handler:
    """Return this process's single shared log-file handler, creating it on first use.

    Every module logger shares one handler instance: separate handlers on the
    same file would each rotate it independently, even within one process.
    """
    global _file_handler
    if _file_handler is None:
        os.makedirs(os.path.dirname(LOG_FILE), exist_ok=True)
        handler = MultiProcessRotatingFileHandler(
            LOG_FILE, maxBytes=LOG_MAX_BYTES, backupCount=LOG_BACKUP_COUNT, encoding='utf-8'
        )
        handler.setLevel(_get_log_level())
        handler.setFormatter(
            _ConfiguredTzFormatter('%(asctime)s - %(name)s - %(levelname)s - [%(funcName)s:%(lineno)d] - %(message)s')
        )
        _file_handler = handler
    return _file_handler


def _level_number(level: str, default: int) -> int:
    """Logging constant of a level name, ``default`` for an unknown name."""
    name = str(level).upper()
    return getattr(logging, name) if name in VALID_LOG_LEVELS else default


def _get_log_level():
    """Convert string log level to logging constant"""
    return _level_number(LOG_LEVEL, logging.INFO)


def setup_logger(name: str, include_console: bool = True, console_level: str | None = None) -> logging.Logger:
    """
    Set up a logger with standard configuration for MyAstroBoard

    Args:
        name: Logger name (typically __name__)
        include_console: Whether to include console output (default: True)
        console_level: Override console log level (DEBUG, INFO, WARNING, ERROR)

    Returns:
        Configured logger instance
    """
    # Return existing logger if already configured
    if name in _loggers:
        return _loggers[name]

    # Create logger
    logger = logging.getLogger(name)
    logger.setLevel(logging.DEBUG)  # Set to DEBUG to capture all levels

    # Clear any existing handlers, closing them first: Python caches loggers
    # globally by name, so a module reload can reach this point for a logger
    # that still carries file handlers from its previous configuration.
    for old_handler in logger.handlers[:]:
        if old_handler is _file_handler:
            continue  # Shared with every other logger; must stay open
        try:
            old_handler.close()
        except Exception:
            pass  # Best-effort close; stream may already be closed/invalid
    logger.handlers.clear()

    # File handler with rotation (one per process, shared by all loggers) - level based on LOG_LEVEL
    logger.addHandler(_get_file_handler())

    # Console handler (optional) - can have different level
    if include_console:
        console_handler = logging.StreamHandler(sys.stdout)

        # Use the specified level, else follow CONSOLE_LOG_LEVEL (WARNING by default, to reduce noise)
        if console_level:
            console_handler.setLevel(_level_number(console_level, logging.WARNING))
        else:
            console_handler.setLevel(_level_number(CONSOLE_LOG_LEVEL, logging.WARNING))
            _console_handlers.add(console_handler)

        console_formatter = _ConfiguredTzFormatter('%(asctime)s - %(name)s - %(levelname)s - %(message)s')
        console_handler.setFormatter(console_formatter)
        logger.addHandler(console_handler)

    # Prevent propagation to root logger
    logger.propagate = False

    # Register logger
    _loggers[name] = logger

    return logger


def get_logger(name: str, include_console: bool = True, console_level: str | None = None) -> logging.Logger:
    """
    Get or create a logger with standard configuration

    Args:
        name: Logger name (typically __name__)
        include_console: Whether to include console output (default: True)
        console_level: Override console log level (DEBUG, INFO, WARNING, ERROR)

    Returns:
        Configured logger instance
    """
    return setup_logger(name, include_console, console_level)


def set_global_log_level(level: str):
    """
    Change log level for all existing loggers

    Args:
        level: Log level (DEBUG, INFO, WARNING, ERROR, CRITICAL)
    """
    global LOG_LEVEL
    LOG_LEVEL = level.upper()
    new_level = _get_log_level()

    if _file_handler is not None:
        _file_handler.setLevel(new_level)


def get_current_log_level():
    """Get current global log level"""
    return LOG_LEVEL


def set_console_log_level(level: str) -> None:
    """Change the console level of every logger that follows CONSOLE_LOG_LEVEL."""
    global CONSOLE_LOG_LEVEL
    CONSOLE_LOG_LEVEL = level.upper()
    new_level = _level_number(CONSOLE_LOG_LEVEL, logging.WARNING)
    for handler in list(_console_handlers):
        handler.setLevel(new_level)


def get_current_console_log_level() -> str:
    """Current console log level (what `docker logs` and the Home Assistant log show)."""
    return CONSOLE_LOG_LEVEL


def env_log_level(variable: str) -> str | None:
    """Level set by the ``LOG_LEVEL``/``CONSOLE_LOG_LEVEL`` environment variable, None when unset or invalid."""
    value = os.environ.get(variable, '').strip().upper()
    return value if value in VALID_LOG_LEVELS else None


def set_log_level_provider(provider: Callable[[], tuple[Any, ...]] | None) -> None:
    """Register the callable returning the UI-chosen ``(file_level, console_level)``, and apply it."""
    global _level_provider, _next_level_refresh
    _level_provider = provider
    _next_level_refresh = 0.0
    refresh_log_levels()


def refresh_log_levels(force: bool = False) -> None:
    """Apply the levels from the provider, unless an environment variable sets them.

    Cheap to call often: it does nothing until LOG_LEVEL_REFRESH_INTERVAL_SECONDS have
    passed since the last refresh, unless ``force`` is set (right after a change).
    """
    global _next_level_refresh
    if _level_provider is None:
        return
    now = time.monotonic()
    if not force and now < _next_level_refresh:
        return
    _next_level_refresh = now + LOG_LEVEL_REFRESH_INTERVAL_SECONDS
    try:
        file_level, console_level = _level_provider()
    except Exception:
        return  # a broken provider must never break logging
    file_level = env_log_level('LOG_LEVEL') or str(file_level).upper()
    console_level = env_log_level('CONSOLE_LOG_LEVEL') or str(console_level).upper()
    if file_level in VALID_LOG_LEVELS and file_level != LOG_LEVEL:
        set_global_log_level(file_level)
    if console_level in VALID_LOG_LEVELS and console_level != CONSOLE_LOG_LEVEL:
        set_console_log_level(console_level)
