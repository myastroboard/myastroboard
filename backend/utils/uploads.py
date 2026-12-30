"""Receive an uploaded file: how large it may be, and how it reaches the disk.

- A file above ``MAX_UPLOAD_BYTES`` is refused.
- A picture must be one the server can show (``image_decode.check_picture``) and loses its private
  metadata (``image_privacy``) before it is written.
- A file appears under its final name once it is complete; a failed upload leaves nothing behind.
"""

import os
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any, BinaryIO

from werkzeug.datastructures import FileStorage

from utils import image_decode
from utils.image_privacy import strip_image_metadata
from utils.logging_config import get_logger

logger = get_logger(__name__)

# Pictures and Observation Log attachments. The browser checks it before sending (MAX_UPLOAD_BYTES
# in static/js/api_helper.js; a test keeps both in step).
MAX_UPLOAD_BYTES = 100 * 1024 * 1024
# What multipart framing and the other form fields add to a file
MULTIPART_MARGIN_BYTES = 1024 * 1024
# Files next to the user files that are none: an upload being received, a file being rewritten
WORKING_SUFFIXES = ('.lock', '.part', '.tmp')


class FileTooLargeError(ValueError):
    """The file is larger than ``MAX_UPLOAD_BYTES``."""


def upload_size(upload: FileStorage) -> int:
    """The size of the received file in bytes; it is read from its start afterwards."""
    size = upload.stream.seek(0, os.SEEK_END)
    upload.stream.seek(0)
    return size


def clean_picture(data: bytes) -> bytes:
    """``data`` without its private metadata, checked to be a picture the server can show.

    Raises ``ValueError``: ``image_decode.PictureTooLargeError`` for a picture too costly to decode.
    """
    image_decode.check_picture(data)
    return strip_image_metadata(data)


def store_upload(upload: FileStorage, path: str, *, picture: bool) -> None:
    """Write the uploaded file to ``path``, cleaned when it is a ``picture``.

    Raises ``ValueError`` when it is refused (see ``refusal``), ``OSError`` when it cannot be written.
    """
    size = upload_size(upload)
    if size > MAX_UPLOAD_BYTES:
        raise FileTooLargeError(f'{size} bytes')
    if not picture:
        with complete_file(path) as handle:
            upload.save(handle)
        return
    with image_decode.picture_memory(2 * size):  # the file as received, and cleaned
        cleaned = clean_picture(upload.stream.read())
        with complete_file(path) as handle:
            handle.write(cleaned)


@contextmanager
def complete_file(path: str) -> Iterator[BinaryIO]:
    """A file to write that appears at ``path`` once it is whole, or not at all."""
    temporary = f'{path}.part'
    try:
        with open(temporary, 'wb') as handle:
            yield handle
        os.replace(temporary, path)
    except BaseException:
        remove_quietly(temporary)
        raise


def remove_quietly(path: str) -> None:
    """Delete a file that must not stay; one that is already gone is fine."""
    try:
        os.remove(path)
    except FileNotFoundError:
        pass
    except OSError as error:
        logger.warning(f'Could not remove {os.path.basename(path)}: {error}')


def refusal(error: ValueError) -> tuple[dict[str, Any], int]:
    """The JSON body and HTTP status telling the browser why ``store_upload`` refused a file."""
    if isinstance(error, FileTooLargeError):
        return {
            'error': 'File is too large',
            'error_key': 'upload.error_file_too_large',
            'max_bytes': MAX_UPLOAD_BYTES,
        }, 413
    if isinstance(error, image_decode.PictureTooLargeError):
        return {'error': 'Picture is too large', 'error_key': 'upload.error_picture_too_large'}, 413
    return {'error': 'Invalid image file', 'error_key': 'upload.error_picture_invalid'}, 400
