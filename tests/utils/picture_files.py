"""Picture files for the tests: real small ones, and small ones whose header announces a large picture."""

import io
import struct
import zlib

from PIL import Image

JPEG_SOI = b'\xff\xd8'
JPEG_EOI = b'\xff\xd9'


def encoded(image: Image.Image, fmt: str, **params) -> bytes:
    buffer = io.BytesIO()
    image.save(buffer, format=fmt, **params)
    return buffer.getvalue()


def png_announcing(width: int, height: int, colour_type: int = 2, bit_depth: int = 8) -> bytes:
    """A PNG of a few bytes whose header announces ``width`` x ``height`` pixels."""
    header = b'IHDR' + struct.pack('>IIBBBBB', width, height, bit_depth, colour_type, 0, 0, 0)
    chunk = struct.pack('>I', 13) + header + struct.pack('>I', zlib.crc32(header))
    return b'\x89PNG\r\n\x1a\n' + chunk + b'\x00\x00\x00\x00IEND' + struct.pack('>I', zlib.crc32(b'IEND'))


def jpeg_segment(marker: int, payload: bytes) -> bytes:
    return bytes((0xFF, marker)) + struct.pack('>H', len(payload) + 2) + payload


def jpeg_announcing(
    width: int,
    height: int,
    *,
    frame: int = 0xC0,
    sampling: tuple[int, ...] = (0x22, 0x11, 0x11),
    scans: tuple[int, ...] = (3,),
) -> bytes:
    """A JPEG of a few bytes; ``scans`` gives the number of components in each of its scans."""
    components = b''.join(bytes((index + 1, factors, 0)) for index, factors in enumerate(sampling))
    body = jpeg_segment(frame, struct.pack('>BHHB', 8, height, width, len(sampling)) + components)
    for count in scans:
        body += jpeg_segment(0xDA, bytes((count,)) + b'\x01\x00' * count + b'\x00\x3f\x00') + b'\x12\x34'
    return JPEG_SOI + body + JPEG_EOI


def webp_announcing(width: int, height: int) -> bytes:
    """A WebP of a few bytes whose extended header announces ``width`` x ``height`` pixels."""
    payload = b'\x00' * 4 + (width - 1).to_bytes(3, 'little') + (height - 1).to_bytes(3, 'little')
    body = b'WEBPVP8X' + len(payload).to_bytes(4, 'little') + payload
    return b'RIFF' + len(body).to_bytes(4, 'little') + body
