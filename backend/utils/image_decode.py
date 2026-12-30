"""Open stored and uploaded pictures within a fixed amount of memory.

Every picture the server decodes goes through this module (``tests/utils/test_image_decode.py``
checks that no other module opens one), because the size of a file says nothing about the memory
its picture takes: that depends on the number of pixels and on the format. Measured with the pinned
Pillow, for 100 megapixels: about 10 MB for a standard JPEG (decoded straight at 1/8 of its size),
300 to 600 MB for a progressive one, 400 MB for a PNG and 1.6 GB for a WebP.

- The cost of a picture is worked out from its header, before Pillow opens it. Above
  ``PICTURE_MEMORY_BYTES`` it is not decoded at all (``PictureTooLargeError``).
- The pictures being decoded, and the uploads being read, share that same amount in each process:
  a picture waits for its turn when the others leave too little room (``picture_memory``).
- The picture is reduced while it is converted, so no second full-size copy is made.

An upload is refused when the server could never show it (``check_picture``). A picture already
stored that is above the limit stays as it is: it is served whole, without a preview.
"""

import io
import math
import os
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass

from PIL import Image

from utils import image_container

# What the pictures being handled may take together, in each process. The smallest supported server
# has 1 GB, of which the application uses about 520 MB at its peak (docs/1.INSTALLATION.md). It lets
# through a 26-megapixel WebP, the costliest common case, and a 110-megapixel PNG.
PICTURE_MEMORY_BYTES = 450 * 1024 * 1024
# Pillow itself opens nothing larger (twice its MAX_IMAGE_PIXELS)
MAX_PICTURE_PIXELS = 178_000_000
MAX_PICTURE_SIDE = 65_535  # the largest a JPEG can say
# A progressive JPEG usually has about 10 scans; each one goes over the whole picture again
MAX_JPEG_SCANS = 50

# A picture is first reduced by a whole factor that leaves at least this many times the wanted
# size, then resampled: as good as resampling the original, for a fraction of the time.
_REDUCING_GAP = 2
_MAX_FACTOR = 8  # what the JPEG decoder can do by itself
_BAND_ROWS = 128
# Nothing is shown larger than this by the server (the stream and MQTT); what an upload must allow
_LARGEST_WANTED = (1280, 1280)

_PNG_PALETTE, _PNG_GRAY = 3, 0

_TRANSPOSE_BY_ORIENTATION = {
    2: Image.Transpose.FLIP_LEFT_RIGHT,
    3: Image.Transpose.ROTATE_180,
    4: Image.Transpose.FLIP_TOP_BOTTOM,
    5: Image.Transpose.TRANSPOSE,
    6: Image.Transpose.ROTATE_270,
    7: Image.Transpose.TRANSVERSE,
    8: Image.Transpose.ROTATE_90,
}
_FIRST_SIDEWAYS_ORIENTATION = 5


class PictureTooLargeError(ValueError):
    """The picture would take more memory than the server gives to pictures."""


class _MemoryBudget:
    """An amount of memory shared by the threads of the process, first come, first served."""

    def __init__(self) -> None:
        self._turn = threading.Lock()
        self._changed = threading.Condition()
        self._used = 0
        self._holder = threading.local()

    @contextmanager
    def reserve(self, amount: int) -> Iterator[None]:
        if amount > PICTURE_MEMORY_BYTES:
            raise PictureTooLargeError(f'needs {amount // 1_000_000} MB of memory')
        if getattr(self._holder, 'active', False):
            # Waiting for room while keeping some would block every thread for ever
            raise RuntimeError('picture memory is already reserved by this thread')
        with self._turn, self._changed:  # a large picture is not overtaken for ever by small ones
            self._changed.wait_for(lambda: self._used + amount <= PICTURE_MEMORY_BYTES)
            self._used += amount
        self._holder.active = True
        try:
            yield
        finally:
            self._holder.active = False
            with self._changed:
                self._used -= amount
                self._changed.notify_all()


_budget = _MemoryBudget()


def picture_memory(amount: int):
    """Context manager: hold ``amount`` bytes of the memory given to pictures, waiting for room.

    For code that keeps a picture file in memory. Not to be held while calling the functions
    below, which reserve what they need themselves.
    """
    return _budget.reserve(amount)


@dataclass(frozen=True)
class PictureFile:
    """A picture stored on the server, by its path.

    A type of its own next to ``bytes``: what somebody sent is always content, never a path.
    """

    path: str


@dataclass(frozen=True)
class _Picture:
    """What the header of a file says, and what decoding it costs."""

    format: str
    width: int
    height: int
    decoding_bytes: int  # needed per pixel while the decoder runs
    decoded_bytes: int  # still held per pixel afterwards
    fixed_bytes: int  # held whatever the size asked for
    scalable: bool = False  # the decoder can reduce by itself (JPEG)

    def decoder_scale(self, factor: int) -> int:
        """The part of ``factor`` the decoder takes care of."""
        return max(scale for scale in (1, 2, 4, 8) if scale <= factor) if self.scalable else 1

    def whole_factor(self, factor: int) -> int:
        """The largest reduction up to ``factor`` that is a multiple of the decoder's own."""
        scale = self.decoder_scale(factor)
        return factor // scale * scale

    def cost(self, factor: int, wanted: tuple[int, int]) -> int:
        """Memory needed to reduce the picture ``factor`` times, then resample it to ``wanted``."""
        scale = self.decoder_scale(factor)
        pixels = math.ceil(self.width / scale) * math.ceil(self.height / scale)
        reduced_width, reduced_height = math.ceil(self.width / factor), math.ceil(self.height / factor)
        # Resampling works on the width, then on the height; the result is converted once more
        copies = reduced_width * reduced_height + wanted[0] * reduced_height + 2 * wanted[0] * wanted[1]
        return self.fixed_bytes + max(pixels * self.decoding_bytes, pixels * self.decoded_bytes + copies * 4)


def _jpeg_picture(data: bytes) -> _Picture:
    layout = image_container.jpeg_layout(data)
    if layout.scans > MAX_JPEG_SCANS:
        raise PictureTooLargeError(f'JPEG made of {layout.scans} scans')
    fixed = layout.exif_bytes * 50  # Pillow unpacks the EXIF block of a JPEG when it opens it
    if layout.whole_picture_buffered:
        # libjpeg keeps every coefficient (2 bytes) of the picture, whatever the size asked for
        most_h = max(h for h, _v in layout.sampling)
        most_v = max(v for _h, v in layout.sampling)
        for h, v in layout.sampling:
            blocks_wide = math.ceil(layout.width / (8 * most_h)) * h
            blocks_high = math.ceil(layout.height / (8 * most_v)) * v
            fixed += blocks_wide * blocks_high * 64 * 2
    return _Picture('JPEG', layout.width, layout.height, 4, 4, fixed, scalable=True)


def _picture(head: bytes, file_size: int, read_all: Callable[[], bytes]) -> _Picture:
    """What the file starting with ``head`` holds. Raises ``ValueError`` when it is no picture."""
    if head.startswith(image_container.JPEG_SOI):
        picture = _jpeg_picture(read_all())
    elif head.startswith(image_container.PNG_SIGNATURE):
        width, height, colours = image_container.png_layout(head)
        pixel_bytes = {_PNG_PALETTE: 1, _PNG_GRAY: 2}.get(colours, 4)
        picture = _Picture('PNG', width, height, pixel_bytes, pixel_bytes, 0)
    elif image_container.is_webp(head):
        # Two canvases, the decoded frame and Pillow's copy of it, next to the file itself
        picture = _Picture('WEBP', *image_container.webp_size(head), 16, 12, file_size)
    elif image_container.is_gif(head):
        picture = _Picture('GIF', *image_container.gif_size(head), 2, 2, 0)
    else:
        raise ValueError('Unsupported or unrecognised image format')

    if not picture.width or not picture.height:
        raise ValueError('Picture without pixels')
    if max(picture.width, picture.height) > MAX_PICTURE_SIDE or picture.width * picture.height > MAX_PICTURE_PIXELS:
        raise PictureTooLargeError(f'{picture.width} x {picture.height} pixels')
    if picture.cost(_MAX_FACTOR, _LARGEST_WANTED) > PICTURE_MEMORY_BYTES:
        raise PictureTooLargeError(f'{picture.width} x {picture.height} pixels in {picture.format}')
    return picture


def check_picture(data: bytes) -> None:
    """Raise ``ValueError`` when ``data`` is not a picture the server can show.

    ``PictureTooLargeError`` when it is one, but too costly to decode. Only the structure of the
    file is read.
    """
    _picture(data[:64], len(data), lambda: data)


def _picture_at(path: str) -> _Picture:
    size = os.path.getsize(path)
    with open(path, 'rb') as handle:
        head = handle.read(64)
        if not head.startswith(image_container.JPEG_SOI):
            return _picture(head, size, handle.read)
        with picture_memory(size):
            handle.seek(0)
            return _picture(head, size, handle.read)


def _reduced_copy(image: Image.Image, factor: int, mode: str) -> Image.Image:
    """``image`` in ``mode`` and ``factor`` times smaller, converted a few rows at a time."""
    width, height = image.size
    result = Image.new(mode, (math.ceil(width / factor), math.ceil(height / factor)))
    rows = math.ceil(_BAND_ROWS / factor) * factor
    for top in range(0, height, rows):
        band = image.crop((0, top, width, min(top + rows, height)))
        # Transparent pixels must not bleed their hidden colour into their neighbours (RGBa)
        band = band.convert('RGBA').convert('RGBa') if mode == 'RGBa' else band.convert('RGB')
        result.paste(band.reduce(factor) if factor > 1 else band, (0, top // factor))
    return result


# Given the upright size of the picture: the size wanted, and the part of the picture to show
_Framing = Callable[[int, int], tuple[tuple[int, int], tuple[float, float, float, float]]]


def _load(source: PictureFile | bytes, framing: _Framing, alpha: bool) -> Image.Image:
    if isinstance(source, PictureFile):
        picture, opened = _picture_at(source.path), source.path
    else:
        picture, opened = _picture(source[:64], len(source), lambda: source), io.BytesIO(source)

    # Which way up the picture is comes with the opened file: allow for both
    gaps: list[float] = []
    wanted = (1, 1)
    for size in ((picture.width, picture.height), (picture.height, picture.width)):
        (wanted_w, wanted_h), (left, top, right, bottom) = framing(*size)
        gaps.append(min((right - left) / wanted_w, (bottom - top) / wanted_h) / _REDUCING_GAP)
        wanted = max(wanted[0], wanted_w), max(wanted[1], wanted_h)
    factor = max(1, math.floor(min(gaps)))
    while factor < _MAX_FACTOR and picture.cost(picture.whole_factor(factor), wanted) > PICTURE_MEMORY_BYTES:
        factor += 1
    factor = picture.whole_factor(factor)
    scale = picture.decoder_scale(factor)

    with (
        picture_memory(picture.cost(factor, wanted)),
        Image.open(opened, formats=[picture.format]) as image,
    ):
        if image.size != (picture.width, picture.height):
            raise ValueError('The picture is not the size its header says')
        orientation = image_container.exif_orientation(image.info.get('exif') or b'') or 1
        sideways = orientation >= _FIRST_SIDEWAYS_ORIENTATION
        size, box = framing(*(reversed(image.size) if sideways else image.size))
        if sideways:
            size, box = (size[1], size[0]), (box[1], box[0], box[3], box[2])

        shrunk = 1.0  # by how much ``working`` is smaller than the picture
        if scale > 1:
            drafted = image.draft(None, (max(1, picture.width // scale), max(1, picture.height // scale)))
            shrunk = picture.width / drafted[1][2] if drafted else 1.0
        image.load()
        has_alpha = image.mode in ('RGBA', 'LA') or (image.mode == 'P' and 'transparency' in image.info)
        mode = 'RGBa' if alpha and has_alpha else 'RGB'
        working: Image.Image = image
        if factor > scale or image.mode != mode:
            working = _reduced_copy(image, factor // scale, mode)
            shrunk *= factor // scale
        left, top, right, bottom = (edge / shrunk for edge in box)
        result = working.resize(size, Image.Resampling.LANCZOS, box=(left, top, right, bottom))
    if result.mode == 'RGBa':
        result = result.convert('RGBA')
    if orientation in _TRANSPOSE_BY_ORIENTATION:
        result = result.transpose(_TRANSPOSE_BY_ORIENTATION[orientation])
    return result


def fit_inside(source: PictureFile | bytes, max_side: int, alpha: bool = False) -> Image.Image:
    """The whole picture (stored, or the bytes of a file), upright, at most ``max_side`` pixels long.

    Never enlarged. In RGB, or RGBA with ``alpha`` when the picture has transparent parts.
    Raises ``ValueError`` (``PictureTooLargeError``) or ``OSError`` when it cannot be decoded.
    """

    def _whole(width: int, height: int) -> tuple[tuple[int, int], tuple[float, float, float, float]]:
        ratio = min(1.0, max_side / max(width, height))
        return (max(1, round(width * ratio)), max(1, round(height * ratio))), (0, 0, width, height)

    return _load(source, _whole, alpha)


def fill_frame(source: PictureFile | bytes, frame_width: int, frame_height: int, alpha: bool = False) -> Image.Image:
    """The centre of the picture, upright, cropped and resized to exactly the frame.

    Same source, modes and errors as ``fit_inside``.
    """

    def _centre(width: int, height: int) -> tuple[tuple[int, int], tuple[float, float, float, float]]:
        ratio = min(width / frame_width, height / frame_height)
        left, top = max(0.0, (width - frame_width * ratio) / 2), max(0.0, (height - frame_height * ratio) / 2)
        return (frame_width, frame_height), (left, top, width - left, height - top)

    return _load(source, _centre, alpha)
