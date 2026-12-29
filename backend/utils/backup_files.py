"""The pictures and attachments of a backup being restored.

A new file is complete before an old one goes, so a restore that fails, whatever the reason, leaves
every file the instance had:

1. ``unpack()`` writes the files to a working directory inside the folder they belong to: that
   folder may be a mount of its own (a network share), and a rename must stay on one file system.
   Pictures lose their private metadata on the way, as on upload.
2. ``publish()`` moves them into the folder, next to what it already holds. An uploaded file has a
   name of its own and its picture never changes, so taking the place of a file is harmless.
3. ``remove_others()``, once the database is committed, deletes what the backup does not hold.

Used as a context manager: leaving it removes the working directory and, after a failure, the files
that were added.
"""

import os
import shutil
import zipfile
import zlib
from collections.abc import Iterable, Iterator
from types import TracebackType
from typing import Self

from utils import image_decode, uploads
from utils.image_privacy import PICTURE_EXTENSIONS, strip_image_metadata
from utils.logging_config import get_logger

logger = get_logger(__name__)

# A name no uploaded file can have (it starts with a dot); one restore runs at a time
WORKING_DIR = '.restore'

# Left on the disk, which usually holds the database too
_FREE_SPACE_MARGIN_BYTES = 200 * 1024 * 1024
_COPY_BYTES = 1024 * 1024

# What reading a damaged member of an archive raises
UNREADABLE_MEMBER_ERRORS = (zipfile.BadZipFile, zlib.error, EOFError)


class FilesNotRestoredError(Exception):
    """The files cannot be restored; ``reason`` is written here and can be shown to the administrator."""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


def stored_files(directory: str) -> Iterator[str]:
    """The path, relative to ``directory``, of every user file in it."""
    for root, folders, names in os.walk(directory):
        folders[:] = sorted(folder for folder in folders if folder != WORKING_DIR)
        for name in sorted(names):
            if not name.endswith(uploads.WORKING_SUFFIXES):
                yield os.path.relpath(os.path.join(root, name), directory)


def clear_working_dirs(directories: Iterable[str]) -> None:
    """Remove what a restore interrupted by a stop of the application left behind."""
    for directory in directories:
        working = os.path.join(directory, WORKING_DIR)
        if os.path.isdir(working):
            shutil.rmtree(working, ignore_errors=True)
            logger.info(f'Removed the working files of an interrupted restore in {os.path.basename(directory)}')


def _same_content(path: str, data: bytes) -> bool:
    try:
        if os.path.getsize(path) != len(data):
            return False
        view = memoryview(data)
        with open(path, 'rb') as handle:
            return all(
                handle.read(_COPY_BYTES) == view[start : start + _COPY_BYTES]
                for start in range(0, len(data), _COPY_BYTES)
            )
    except OSError:
        return False


class FileRestore:
    """The files of an archive, on their way to the folders they belong to."""

    def __init__(self, members: dict[str, list[tuple[zipfile.ZipInfo, str]]]):
        """``members``: directory -> the archive members it gets, each with its relative path."""
        self._members = members
        # (directory, relative path), once each: two names of an archive can come down to the same file
        self._unpacked: dict[tuple[str, str], None] = {}
        self._added: list[str] = []
        self._others: list[str] = []
        self.restored = 0
        # Pictures whose metadata could not be removed (damaged, or too large): kept as they are
        self.not_cleaned = 0

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self, error_type: type[BaseException] | None, _error: BaseException | None, _traceback: TracebackType | None
    ) -> None:
        if error_type is not None:
            for path in self._added:
                uploads.remove_quietly(path)
        for directory in self._members:
            shutil.rmtree(os.path.join(directory, WORKING_DIR), ignore_errors=True)

    def unpack(self, archive: zipfile.ZipFile) -> None:
        """Write every file to the working directories. Raises ``FilesNotRestoredError``."""
        clear_working_dirs(self._members)
        for directory, members in self._members.items():
            for info, relative in members:
                try:
                    self._unpack_member(archive, info, directory, relative)
                except UNREADABLE_MEMBER_ERRORS:
                    raise FilesNotRestoredError(f'{info.filename} cannot be read - archive may be corrupt') from None
                self.restored += 1

    def _unpack_member(self, archive: zipfile.ZipFile, info: zipfile.ZipInfo, directory: str, relative: str) -> None:
        if relative.lower().endswith((*PICTURE_EXTENSIONS, '.gif')):
            in_memory = 2 * info.file_size  # the picture as archived, and cleaned
            if in_memory <= image_decode.PICTURE_MEMORY_BYTES:
                with image_decode.picture_memory(in_memory), archive.open(info) as source:
                    self._unpack_picture(source.read(info.file_size + 1), directory, relative)
                return
            self._report_not_cleaned(relative)
        with (
            archive.open(info) as source,
            open(self._working_file(directory, relative, info.file_size), 'wb') as target,
        ):
            shutil.copyfileobj(source, target, _COPY_BYTES)

    def _unpack_picture(self, data: bytes, directory: str, relative: str) -> None:
        try:
            data = strip_image_metadata(data)
        except ValueError:
            self._report_not_cleaned(relative)
        # A picture already there is left alone: restoring on the same instance then needs little room
        if _same_content(os.path.join(directory, relative), data):
            return
        with open(self._working_file(directory, relative, len(data)), 'wb') as target:
            target.write(data)

    def _report_not_cleaned(self, relative: str) -> None:
        self.not_cleaned += 1
        logger.warning(f'Restore: metadata of {os.path.basename(relative)} could not be removed, picture kept as it is')

    def _working_file(self, directory: str, relative: str, size: int) -> str:
        path = os.path.join(directory, WORKING_DIR, relative)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        if shutil.disk_usage(directory).free < size + _FREE_SPACE_MARGIN_BYTES:
            raise FilesNotRestoredError('Not enough free disk space for the pictures and attachments of this backup')
        self._unpacked[directory, relative] = None
        return path

    def publish(self) -> None:
        """Move the unpacked files into their folders, and note which others are there."""
        for directory, relative in self._unpacked:
            destination = os.path.join(directory, relative)
            os.makedirs(os.path.dirname(destination), exist_ok=True)
            if not os.path.exists(destination):
                self._added.append(destination)
            os.replace(os.path.join(directory, WORKING_DIR, relative), destination)
        for directory, members in self._members.items():
            kept = {os.path.normpath(relative) for _info, relative in members}
            self._others += [os.path.join(directory, name) for name in stored_files(directory) if name not in kept]

    def remove_others(self) -> None:
        """Delete the files the backup does not hold: they belong to the data it replaced."""
        self._added.clear()  # the database is committed: they stay, whatever happens next
        for path in self._others:
            uploads.remove_quietly(path)
