"""Strip privacy-sensitive metadata (EXIF GPS, camera serials, XMP, IPTC, comments) from images.

Photos uploaded to the Astrodex or attached to an observation session are served to other users
of the instance. Camera and phone files routinely embed the GPS position they were taken at -
usually the observer's garden - plus camera serial numbers and owner names. This module removes
that metadata before the file is written to disk.

The stripping works on the container structure only (JPEG segments, PNG chunks, WebP RIFF chunks):
the compressed pixel data is copied byte for byte and is never decoded or re-encoded, so an
astrophoto keeps its exact quality and bit depth. Kept on purpose:

- JPEG: JFIF (APP0), ICC colour profile (APP2 ``ICC_PROFILE``), Adobe colour transform (APP14),
  and the EXIF orientation - rewritten as a minimal EXIF block holding only that tag, so phone
  photos are not displayed sideways.
- PNG: every chunk except the text/metadata ones (``tEXt``, ``zTXt``, ``iTXt``, ``eXIf``, ``tIME``).
- WebP: every chunk except ``EXIF`` / ``XMP``; the orientation is re-added as a minimal EXIF chunk.

Anything after the end-of-image marker is dropped (phones append secondary images there - HDR gain
maps, depth maps - each with its own EXIF). GIF has no EXIF/GPS in practice and is returned as is.
"""

import io
import os
from typing import Any

from PIL import Image

from utils import image_container
from utils.logging_config import get_logger

logger = get_logger(__name__)

_EXIF_ORIENTATION_TAG = 0x0112

_JPEG_APP0 = 0xE0
_JPEG_APP1 = 0xE1
_JPEG_APP2 = 0xE2
_JPEG_KEEP_APP_MARKERS = {_JPEG_APP0, 0xEE}  # APP0 (JFIF), APP14 (Adobe); APP2 is filtered by payload
_JPEG_COMMENT = 0xFE

_PNG_DROP_CHUNKS = {b'tEXt', b'zTXt', b'iTXt', b'eXIf', b'tIME'}

_WEBP_VP8X_EXIF_FLAG = 0x08
_WEBP_VP8X_XMP_FLAG = 0x04


class _KeptRanges:
    """The parts of a file that are kept, as positions: neighbours merge, so the list stays short."""

    def __init__(self, data: bytes):
        self._view = memoryview(data)
        self._ranges: list[list[int]] = []

    def add(self, start: int, end: int) -> None:
        if self._ranges and self._ranges[-1][1] == start:
            self._ranges[-1][1] = end
        else:
            self._ranges.append([start, end])

    def parts(self) -> list[memoryview]:
        return [self._view[start:end] for start, end in self._ranges]

    def __bool__(self) -> bool:
        return bool(self._ranges)


def _orientation_exif(orientation: int) -> bytes:
    """A minimal EXIF block (with the ``Exif\\0\\0`` header) that only carries the orientation."""
    exif = Image.Exif()
    exif[_EXIF_ORIENTATION_TAG] = orientation
    return exif.tobytes()


def _keep_jpeg_segment(data: bytes, marker: int | None, start: int) -> bool:
    if marker is None:  # the compressed picture
        return True
    if marker == _JPEG_APP2:
        return data.startswith(b'ICC_PROFILE\x00', start + 4)
    if 0xE0 <= marker <= 0xEF:
        return marker in _JPEG_KEEP_APP_MARKERS
    return marker != _JPEG_COMMENT


def _strip_jpeg(data: bytes) -> bytes:
    leading = _KeptRanges(data)  # the APP0 segments the file starts with: the orientation goes after them
    rest = _KeptRanges(data)
    orientation: int | None = None
    for marker, start, end in image_container.jpeg_segments(data):
        if marker == _JPEG_APP1 and orientation is None and data.startswith(image_container.EXIF_HEADER, start + 4):
            orientation = image_container.exif_orientation(data, start + 4, end)
        if _keep_jpeg_segment(data, marker, start):
            (leading if marker == _JPEG_APP0 and not rest else rest).add(start, end)

    exif_segment = b''
    if orientation is not None:
        exif = _orientation_exif(orientation)
        exif_segment = b'\xff\xe1' + (len(exif) + 2).to_bytes(2, 'big') + exif
    return b''.join([image_container.JPEG_SOI, *leading.parts(), exif_segment, *rest.parts()])


def _strip_png(data: bytes) -> bytes:
    kept = _KeptRanges(data)
    for chunk_type, start, end in image_container.png_chunks(data):
        if chunk_type not in _PNG_DROP_CHUNKS:
            kept.add(start, end)
    if not kept:
        raise ValueError('PNG without chunks')
    return b''.join([image_container.PNG_SIGNATURE, *kept.parts()])


def _strip_webp(data: bytes) -> bytes:
    before = _KeptRanges(data)
    extended_header = bytearray()  # says in its first payload byte which metadata the file holds
    after = _KeptRanges(data)
    orientation: int | None = None
    for fourcc, start, payload_end, end in image_container.webp_chunks(data):
        if fourcc == b'EXIF':
            orientation = orientation or image_container.exif_orientation(data, start + 8, payload_end)
        elif fourcc == b'VP8X' and not extended_header and payload_end > start + 8:
            extended_header = bytearray(data[start:end])
        elif fourcc != b'XMP ':
            (after if extended_header else before).add(start, end)
    if not (before or extended_header or after):
        raise ValueError('WebP without chunks')

    exif_chunk = b''
    if extended_header:
        extended_header[8] &= ~(_WEBP_VP8X_EXIF_FLAG | _WEBP_VP8X_XMP_FLAG)
        if orientation is not None:
            extended_header[8] |= _WEBP_VP8X_EXIF_FLAG
            exif = _orientation_exif(orientation)[len(image_container.EXIF_HEADER) :]
            # The spec places EXIF after the image data, i.e. at the end of the file.
            exif_chunk = b'EXIF' + len(exif).to_bytes(4, 'little') + exif + b'\x00' * (len(exif) % 2)

    parts = [b'WEBP', *before.parts(), extended_header, *after.parts(), exif_chunk]
    size = sum(len(part) for part in parts)
    return b''.join([b'RIFF', size.to_bytes(4, 'little'), *parts])


def strip_image_metadata(data: bytes) -> bytes:
    """Return ``data`` without its privacy-sensitive metadata; see the module docstring.

    The format is detected from the file signature, not the extension. Raises ``ValueError``
    when ``data`` is not a JPEG, PNG, WebP or GIF image, or its structure is corrupt.
    """
    if data.startswith(image_container.JPEG_SOI):
        return _strip_jpeg(data)
    if data.startswith(image_container.PNG_SIGNATURE):
        return _strip_png(data)
    if image_container.is_webp(data):
        return _strip_webp(data)
    if image_container.is_gif(data):
        return data
    raise ValueError('Unsupported or unrecognised image format')


# ---------------------------------------------------------------------------
# Pictures stored before the upload stripping existed (before 1.6.4)
# ---------------------------------------------------------------------------

_PICTURE_EXTENSIONS = ('.jpg', '.jpeg', '.png', '.webp')


def _decodes(data: bytes) -> bool:
    """True when ``data`` still opens as an image (a safety net before replacing a file)."""
    try:
        with Image.open(io.BytesIO(data)) as image:
            image.verify()
        return True
    except Exception:
        return False


def strip_stored_pictures(directories: list[str], dry_run: bool = False) -> dict[str, Any]:
    """Strip the metadata of every picture already stored in ``directories`` (not recursive).

    For pictures uploaded before the upload stripping existed. Same lossless stripping as on
    upload; a file is replaced only when something was removed and the result still decodes,
    and the replacement is atomic (temporary file, then rename). Files that are not pictures
    are left alone. ``dry_run`` counts without writing (and skips the decode check, which only
    guards a write).

    Returns ``{'scanned', 'cleaned', 'unchanged', 'failed'}``.
    """
    counts = {'scanned': 0, 'cleaned': 0, 'unchanged': 0, 'failed': 0}
    for directory in directories:
        base_dir = os.path.realpath(directory)
        if not os.path.isdir(base_dir):
            continue
        for filename in sorted(os.listdir(base_dir)):
            if not filename.lower().endswith(_PICTURE_EXTENSIONS):
                continue
            path = os.path.realpath(os.path.join(base_dir, filename))
            if not path.startswith(base_dir + os.sep) or not os.path.isfile(path):
                continue
            counts['scanned'] += 1
            try:
                with open(path, 'rb') as handle:
                    original = handle.read()
                cleaned = strip_image_metadata(original)
                if cleaned == original:
                    counts['unchanged'] += 1
                    continue
                # Decoding is the slow part: only done before a file is actually replaced
                if not dry_run:
                    if not _decodes(cleaned):
                        raise ValueError('stripped picture no longer decodes')
                    temporary = f'{path}.tmp'
                    with open(temporary, 'wb') as handle:
                        handle.write(cleaned)
                    os.replace(temporary, path)
                counts['cleaned'] += 1
            except Exception as error:
                counts['failed'] += 1
                logger.warning(f'Picture metadata: could not clean {filename}: {error}')
    return counts
