"""Read the structure of JPEG, PNG, WebP and GIF files without decoding a pixel.

Used to take the metadata out of an uploaded picture (``utils/image_privacy.py``) and to know how
large a picture is before opening it (``utils/image_decode.py``). The file is walked once, segment
by segment, as positions in the original bytes: nothing is copied, and a file made of an absurd
number of segments is refused, so reading a structure costs little whatever the file holds.

Every function raises ``ValueError`` on a structure it cannot follow.
"""

import re
import struct
from collections.abc import Iterator
from dataclasses import dataclass

JPEG_SOI = b'\xff\xd8'
PNG_SIGNATURE = b'\x89PNG\r\n\x1a\n'
EXIF_HEADER = b'Exif\x00\x00'

JPEG_SOS = 0xDA
JPEG_EOI = 0xD9
_JPEG_APP1 = 0xE1
# Frames a browser shows: baseline, extended and progressive (not lossless, hierarchical or arithmetic)
_JPEG_FRAMES = {0xC0, 0xC1, 0xC2}
_JPEG_PROGRESSIVE = 0xC2
# Start-of-frame markers; 0xC4, 0xC8 and 0xCC in the same range mean something else
_JPEG_ANY_FRAME = set(range(0xC0, 0xD0)) - {0xC4, 0xC8, 0xCC}

# A 100 MB PNG written in 8 KB pieces has about 12,000 chunks; a JPEG or WebP rarely has 100
MAX_SEGMENTS = 100_000

_NOT_FF = re.compile(rb'[^\xff]')
# Inside scan data a 0xFF byte is followed by 0x00 (stuffing) or RSTn; anything else is a marker
_MARKER_IN_SCAN = re.compile(rb'\xff[^\x00\xd0-\xd7\xff]')

_EXIF_ORIENTATION_TAG = 0x0112
_EXIF_INTEGER_FORMATS = {3: 'H', 4: 'I'}  # SHORT, LONG


@dataclass(frozen=True)
class JpegLayout:
    """What decides how much memory a JPEG takes to decode."""

    width: int
    height: int
    sampling: tuple[tuple[int, int], ...]  # (horizontal, vertical) factors of each component
    whole_picture_buffered: bool  # progressive, or components sent one after the other
    scans: int
    exif_bytes: int


def is_webp(data: bytes) -> bool:
    return data[:4] == b'RIFF' and data[8:12] == b'WEBP'


def is_gif(data: bytes) -> bool:
    return data[:6] in (b'GIF87a', b'GIF89a')


def exif_orientation(payload: bytes, start: int = 0, end: int | None = None) -> int | None:
    """The orientation (2-8) stored in the EXIF block ``payload[start:end]``, None when absent or normal.

    Reads the one tag needed from the first directory and nothing else: the other tags of an
    uploaded file are never unpacked.
    """
    end = len(payload) if end is None else min(end, len(payload))
    if payload.startswith(EXIF_HEADER, start, end):
        start += len(EXIF_HEADER)
    order = {b'II*\x00': '<', b'MM\x00*': '>'}.get(bytes(payload[start : min(start + 4, end)]))
    if order is None:
        return None
    try:
        directory = start + struct.unpack_from(f'{order}I', payload, start + 4)[0]
        if directory + 2 > end:
            return None
        entries = struct.unpack_from(f'{order}H', payload, directory)[0]
        for entry in range(directory + 2, min(directory + 2 + entries * 12, end - 11), 12):
            tag, kind, count = struct.unpack_from(f'{order}HHI', payload, entry)
            if tag != _EXIF_ORIENTATION_TAG:
                continue
            if kind not in _EXIF_INTEGER_FORMATS or count != 1:
                return None
            value = struct.unpack_from(f'{order}{_EXIF_INTEGER_FORMATS[kind]}', payload, entry + 8)[0]
            return value if 2 <= value <= 8 else None
    except struct.error:
        pass  # cut short: the same as no orientation
    return None


def _is_standalone_jpeg_marker(marker: int) -> bool:
    """Markers without a length field: RST0-RST7 and TEM."""
    return 0xD0 <= marker <= 0xD7 or marker == 0x01


def jpeg_segments(data: bytes) -> Iterator[tuple[int | None, int, int]]:
    """``(marker, start, end)`` of each segment after the start-of-image marker, end-of-image included.

    ``data[start:end]`` is the whole segment, marker and length included. The compressed data that
    follows a start-of-scan segment comes as a segment of its own whose marker is None. A file that
    ends inside it (a cut download, which browsers still show) simply has no more segments.
    """
    pos = len(JPEG_SOI)
    for _ in range(MAX_SEGMENTS):
        if pos >= len(data) or data[pos] != 0xFF:
            raise ValueError('Malformed JPEG segment structure')
        marker_at = _NOT_FF.search(data, pos)  # after the fill bytes
        if marker_at is None:
            raise ValueError('Truncated JPEG')
        start = marker_at.start() - 1
        pos = marker_at.end()
        marker = data[start + 1]
        if marker == JPEG_EOI:
            yield marker, start, pos
            return  # what follows (secondary images, vendor data) is not part of the picture
        if _is_standalone_jpeg_marker(marker):
            yield marker, start, pos
            continue
        if pos + 2 > len(data):
            raise ValueError('Truncated JPEG')
        length = int.from_bytes(data[pos : pos + 2], 'big')
        if length < 2 or pos + length > len(data):
            raise ValueError('Invalid JPEG segment length')
        pos += length
        yield marker, start, pos
        if marker == JPEG_SOS:
            following = _MARKER_IN_SCAN.search(data, pos)
            end = following.start() if following else len(data)
            yield None, pos, end
            pos = end
            if pos >= len(data):
                return
    raise ValueError('Too many JPEG segments')


def png_chunks(data: bytes) -> Iterator[tuple[bytes, int, int]]:
    """``(type, start, end)`` of each PNG chunk up to ``IEND``; ``data[start:end]`` is the whole chunk."""
    pos = len(PNG_SIGNATURE)
    for _ in range(MAX_SEGMENTS):
        if pos + 12 > len(data):
            return
        chunk_type = data[pos + 4 : pos + 8]
        end = pos + 12 + int.from_bytes(data[pos : pos + 4], 'big')
        if end > len(data):
            raise ValueError('Invalid PNG chunk length')
        yield chunk_type, pos, end
        if chunk_type == b'IEND':
            return
        pos = end
    raise ValueError('Too many PNG chunks')


def webp_chunks(data: bytes) -> Iterator[tuple[bytes, int, int, int]]:
    """``(type, start, payload end, end)`` of each WebP chunk; ``end`` counts the padding byte."""
    pos = 12
    for _ in range(MAX_SEGMENTS):
        if pos + 8 > len(data):
            return
        size = int.from_bytes(data[pos + 4 : pos + 8], 'little')
        payload_end = pos + 8 + size
        if payload_end > len(data):
            raise ValueError('Invalid WebP chunk length')
        end = min(payload_end + size % 2, len(data))
        yield data[pos : pos + 4], pos, payload_end, end
        pos = end
    raise ValueError('Too many WebP chunks')


def jpeg_layout(data: bytes) -> JpegLayout:
    """The size and coding of a JPEG; the whole file is needed, to count its scans."""
    frame: tuple[int, int, tuple[tuple[int, int], ...]] | None = None
    buffered = False
    scans = 0
    exif_bytes = 0
    for marker, start, end in jpeg_segments(data):
        if marker == _JPEG_APP1 and data.startswith(EXIF_HEADER, start + 4):
            exif_bytes += end - start
        elif marker in _JPEG_ANY_FRAME:
            if frame is not None or marker not in _JPEG_FRAMES:
                raise ValueError('Unsupported JPEG coding')
            frame = _jpeg_frame(data[start + 4 : end])
            buffered = marker == _JPEG_PROGRESSIVE
        elif marker == JPEG_SOS:
            if frame is None or end - start < 5:
                raise ValueError('Malformed JPEG scan')
            scans += 1
            buffered = buffered or data[start + 4] < len(frame[2])
    if frame is None or not scans:
        raise ValueError('JPEG without a picture')
    return JpegLayout(frame[0], frame[1], frame[2], buffered, scans, exif_bytes)


def _jpeg_frame(payload: bytes) -> tuple[int, int, tuple[tuple[int, int], ...]]:
    """``(width, height, sampling factors)`` of a start-of-frame payload."""
    if len(payload) < 6 or len(payload) < 6 + 3 * payload[5] or not payload[5]:
        raise ValueError('Malformed JPEG frame')
    height, width = struct.unpack_from('>HH', payload, 1)
    sampling = tuple((payload[at] >> 4, payload[at] & 15) for at in range(7, 7 + 3 * payload[5], 3))
    if not all(1 <= factor <= 4 for pair in sampling for factor in pair):
        raise ValueError('Malformed JPEG frame')
    return width, height, sampling


def png_layout(head: bytes) -> tuple[int, int, int]:
    """``(width, height, colour type)`` from the first bytes of a PNG."""
    if len(head) < 33 or head[12:16] != b'IHDR':
        raise ValueError('PNG without a header')
    width, height = struct.unpack_from('>II', head, 16)
    return width, height, head[25]


def webp_size(head: bytes) -> tuple[int, int]:
    """``(width, height)`` from the first bytes of a WebP."""
    kind = head[12:16]
    if len(head) >= 30 and kind == b'VP8X':
        return 1 + int.from_bytes(head[24:27], 'little'), 1 + int.from_bytes(head[27:30], 'little')
    if len(head) >= 25 and kind == b'VP8L' and head[20] == 0x2F:
        packed = int.from_bytes(head[21:25], 'little')
        return 1 + (packed & 0x3FFF), 1 + (packed >> 14 & 0x3FFF)
    if len(head) >= 30 and kind == b'VP8 ' and head[23:26] == b'\x9d\x01\x2a':
        width, height = struct.unpack_from('<HH', head, 26)
        return width & 0x3FFF, height & 0x3FFF
    raise ValueError('WebP without a picture')


def gif_size(head: bytes) -> tuple[int, int]:
    """``(width, height)`` from the first bytes of a GIF."""
    if len(head) < 10:
        raise ValueError('GIF without a header')
    width, height = struct.unpack_from('<HH', head, 6)
    return width, height
