"""Tests for utils.image_decode: pictures opened within a fixed amount of memory."""

import io
import re
import struct
import threading
import time
from pathlib import Path

import numpy as np
import pytest
from PIL import Image, ImageOps

from tests.utils.picture_files import encoded, jpeg_announcing, png_announcing, webp_announcing
from utils import image_decode
from utils.image_decode import PictureFile, PictureTooLargeError

_BACKEND = Path(image_decode.__file__).resolve().parents[1]
_ORIENTATION = 0x0112


def _gradient(width: int, height: int, mode: str = 'RGB') -> Image.Image:
    """A smooth picture, different in each corner, so a shifted or turned result shows."""
    x, y = np.meshgrid(np.linspace(0, 255, width), np.linspace(0, 255, height))
    picture = Image.fromarray(np.dstack([x, y, 255 - x]).astype('uint8'), 'RGB')
    if mode in ('RGBA', 'LA'):
        picture = picture.convert(mode)
        picture.putalpha(Image.fromarray(np.where(y > 128, 255, 60).astype('uint8'), 'L'))
        return picture
    return picture.convert(mode)


def _difference(first: Image.Image, second: Image.Image) -> float:
    """Mean difference per pixel and channel, out of 255."""
    assert (first.mode, first.size) == (second.mode, second.size)
    return float(np.abs(np.asarray(first, dtype=float) - np.asarray(second, dtype=float)).mean())


@pytest.fixture
def _no_decoding(monkeypatch):
    """Fail the test if Pillow is asked to open anything."""

    def _refuse(*_args, **_kwargs):
        raise AssertionError('the picture was opened')

    monkeypatch.setattr(image_decode.Image, 'open', _refuse)


def test_no_other_module_opens_a_picture():
    """The limits hold because every picture is opened here.

    ``image_privacy`` only checks that a cleaned file is still a picture, without decoding it.
    """
    opening = re.compile(r'\bImage\.open\(|\bimread\(|\.exif_transpose\(')
    found = {
        path.relative_to(_BACKEND).as_posix()
        for path in _BACKEND.rglob('*.py')
        if opening.search(path.read_text(encoding='utf-8'))
    }
    assert found == {'utils/image_decode.py', 'utils/image_privacy.py'}


class TestLimits:
    @pytest.mark.parametrize(
        'data',
        [
            jpeg_announcing(12_000, 12_000),  # 144 megapixels, decoded at a fraction of its size
            jpeg_announcing(20_000, 6_000),  # a panorama
            jpeg_announcing(9_576, 6_388, frame=0xC2, sampling=(0x11, 0x11, 0x11)),
            jpeg_announcing(10_000, 10_000, frame=0xC2),
            png_announcing(11_656, 8_742),  # 102 megapixels, medium format
            png_announcing(9_576, 6_388, colour_type=6, bit_depth=16),
            webp_announcing(6_248, 4_176),  # 26 megapixels, a common camera
        ],
    )
    def test_real_camera_sizes_are_accepted(self, data, _no_decoding):
        """What today's cameras and mosaics produce goes through, judged on its header alone."""
        image_decode.check_picture(data)

    @pytest.mark.parametrize(
        'data',
        [
            jpeg_announcing(14_000, 14_000),  # more pixels than Pillow opens
            jpeg_announcing(12_000, 12_000, frame=0xC2, sampling=(0x11, 0x11, 0x11)),
            jpeg_announcing(12_000, 12_000, sampling=(0x11, 0x11, 0x11), scans=(1, 1, 1)),
            jpeg_announcing(100, 100, frame=0xC2, scans=(3,) + (1,) * image_decode.MAX_JPEG_SCANS),
            png_announcing(12_000, 12_000),
            png_announcing(1, 70_000),  # a row costs memory too, however short
            webp_announcing(8_000, 6_000),
            b'GIF89a' + struct.pack('<HH', 65_000, 60_000) + b'\x00' * 20,
        ],
    )
    def test_too_costly_pictures_are_refused_without_being_opened(self, data, _no_decoding, tmp_path):
        """The same limit holds for an upload, for bytes in memory and for a file already stored."""
        with pytest.raises(PictureTooLargeError):
            image_decode.check_picture(data)
        with pytest.raises(PictureTooLargeError):
            image_decode.fit_inside(data, 400)
        stored = tmp_path / 'stored.jpg'
        stored.write_bytes(data)
        with pytest.raises(PictureTooLargeError):
            image_decode.fill_frame(PictureFile(str(stored)), 320, 180)
        assert stored.read_bytes() == data

    @pytest.mark.parametrize('kind', [str, str.encode])
    def test_a_stored_file_is_only_opened_when_it_is_said_to_be_one(self, kind, tmp_path):
        """The path of a picture, given as its content, is content that is no picture."""
        stored = tmp_path / 'stored.png'
        stored.write_bytes(encoded(_gradient(40, 26), 'PNG'))
        assert image_decode.fit_inside(PictureFile(str(stored)), 20).size == (20, 13)
        with pytest.raises((TypeError, ValueError)):
            image_decode.fit_inside(kind(str(stored)), 20)

    @pytest.mark.parametrize(
        'data', [b'', b'%PDF-1.4', b'II*\x00' + b'\x00' * 60, png_announcing(0, 10), jpeg_announcing(10, 0)]
    )
    def test_what_is_not_a_picture_is_refused(self, data, _no_decoding):
        """Another kind of file is refused for what it is, not as a picture that is too large."""
        with pytest.raises(ValueError) as raised:
            image_decode.check_picture(data)
        assert not isinstance(raised.value, PictureTooLargeError)

    def test_a_large_exif_block_counts(self, monkeypatch):
        """Pillow unpacks the EXIF block of a JPEG as it opens it: its cost is part of the picture's."""
        exif = Image.Exif()
        exif[0x010E] = 'x' * 40_000
        data = encoded(Image.new('RGB', (16, 16)), 'JPEG', exif=exif.tobytes())
        monkeypatch.setattr(image_decode, '_LARGEST_WANTED', (16, 16))
        monkeypatch.setattr(image_decode, 'PICTURE_MEMORY_BYTES', 1_000_000)
        image_decode.check_picture(encoded(Image.new('RGB', (16, 16)), 'JPEG'))
        with pytest.raises(PictureTooLargeError):
            image_decode.check_picture(data)

    def test_a_picture_larger_than_its_header_says_is_not_decoded(self):
        """A GIF frame may stick out of the announced canvas; Pillow would then grow the picture."""
        data = bytearray(encoded(Image.new('P', (300, 200)), 'GIF'))
        data[6:10] = struct.pack('<HH', 3, 2)
        with pytest.raises(ValueError, match='not the size'):
            image_decode.fit_inside(bytes(data), 100)

    def test_a_costly_picture_is_reduced_more_to_stay_within_the_limit(self, monkeypatch):
        """Near the limit the picture is reduced further before resampling, instead of being refused."""
        data = encoded(_gradient(1200, 800), 'JPEG', quality=90)
        full = image_decode.fit_inside(data, 700)
        monkeypatch.setattr(image_decode, '_LARGEST_WANTED', (700, 700))
        monkeypatch.setattr(image_decode, 'PICTURE_MEMORY_BYTES', 6_000_000)
        assert _difference(image_decode.fit_inside(data, 700), full) < 3

    def test_an_accepted_picture_can_always_be_shown(self, monkeypatch):
        """What the upload check lets through fits at every size the server draws."""
        monkeypatch.setattr(image_decode, 'PICTURE_MEMORY_BYTES', 30_000_000)
        for side in range(1000, 2600, 100):
            data = encoded(Image.new('L', (side, side)), 'PNG')
            try:
                image_decode.check_picture(data)
            except PictureTooLargeError:
                break
            for frame in ((1280, 720), (720, 1280), (1280, 1280)):
                assert image_decode.fill_frame(data, *frame).size == frame
        assert side > 1000


class TestResults:
    @pytest.mark.parametrize('max_side', [40, 150, 390])
    @pytest.mark.parametrize(
        'mode, fmt',
        [
            ('RGB', 'JPEG'),
            ('L', 'JPEG'),
            ('CMYK', 'JPEG'),
            ('RGB', 'PNG'),
            ('L', 'PNG'),
            ('1', 'PNG'),
            ('P', 'PNG'),
            ('RGBA', 'PNG'),
            ('RGB', 'WEBP'),
            ('RGB', 'GIF'),
        ],
    )
    def test_same_picture_as_a_plain_resize(self, mode, fmt, max_side):
        """Reducing in steps gives what decoding everything and resizing once gives."""
        data = encoded(_gradient(400, 260, mode), fmt, **({'quality': 95} if fmt == 'JPEG' else {}))
        result = image_decode.fit_inside(data, max_side)
        with Image.open(io.BytesIO(data)) as reference:
            expected = reference.convert('RGB').resize(result.size, Image.Resampling.LANCZOS)
        assert max(result.size) == max_side
        assert _difference(result, expected) < 2.5

    def test_sixteen_bit_grey(self):
        """A 16-bit grey PNG (a common astronomy export) comes out as Pillow converts it."""
        picture = Image.fromarray((np.arange(300 * 200, dtype='uint16')).reshape(200, 300))
        data = encoded(picture, 'PNG')
        result = image_decode.fit_inside(data, 100)
        expected = picture.convert('RGB').resize(result.size, Image.Resampling.LANCZOS)
        assert _difference(result, expected) < 2.5

    @pytest.mark.parametrize('mode', ['RGBA', 'LA'])
    def test_transparency_is_kept_only_when_asked_for(self, mode):
        """Previews keep it; a frame or an attachment image is plain RGB."""
        data = encoded(_gradient(400, 260, mode), 'PNG')
        kept = image_decode.fit_inside(data, 100, alpha=True)
        assert kept.mode == 'RGBA'
        assert kept.getpixel((50, 5))[3] == 60 and kept.getpixel((50, 60))[3] == 255
        assert image_decode.fit_inside(data, 100).mode == 'RGB'
        assert image_decode.fit_inside(encoded(_gradient(40, 26), 'PNG'), 100, alpha=True).mode == 'RGB'

    def test_transparent_colour_of_a_palette(self):
        """A palette picture with a transparent colour is transparent there."""
        picture = Image.new('P', (300, 200), 1)
        picture.putpalette([0, 0, 0, 200, 30, 30])
        picture.paste(0, (0, 0, 150, 200))
        result = image_decode.fit_inside(encoded(picture, 'PNG', transparency=0), 60, alpha=True)
        assert result.getpixel((5, 20))[3] == 0
        assert result.getpixel((55, 20)) == (200, 30, 30, 255)

    @pytest.mark.parametrize('orientation', range(1, 9))
    @pytest.mark.parametrize('fmt', ['JPEG', 'PNG', 'WEBP'])
    def test_every_orientation_comes_out_upright(self, orientation, fmt):
        """The whole picture and the cropped frame are turned as the camera says."""
        exif = Image.Exif()
        exif[_ORIENTATION] = orientation
        data = encoded(_gradient(300, 180), fmt, exif=exif.tobytes(), **({'quality': 95} if fmt != 'PNG' else {}))
        with Image.open(io.BytesIO(data)) as reference:
            upright = ImageOps.exif_transpose(reference).convert('RGB')
        whole = image_decode.fit_inside(data, 90)
        assert _difference(whole, upright.resize(whole.size, Image.Resampling.LANCZOS)) < 3
        frame = image_decode.fill_frame(data, 80, 45)
        assert _difference(frame, ImageOps.fit(upright, (80, 45), Image.Resampling.LANCZOS)) < 3

    @pytest.mark.parametrize('size', [(1600, 400), (400, 1600), (500, 500), (30, 20), (640, 360)])
    def test_a_frame_is_always_filled(self, size):
        """The centre of the picture, at exactly the size asked for, enlarged when it is small."""
        picture = _gradient(*size)
        frame = image_decode.fill_frame(encoded(picture, 'PNG'), 160, 90)
        assert _difference(frame, ImageOps.fit(picture, (160, 90), Image.Resampling.LANCZOS)) < 3

    @pytest.mark.parametrize('size', [(5000, 3), (3, 5000), (1, 1), (7, 5000)])
    @pytest.mark.parametrize('fmt', ['JPEG', 'PNG'])
    def test_very_thin_pictures(self, size, fmt):
        """A strip a few pixels wide keeps at least one pixel each way."""
        result = image_decode.fit_inside(encoded(_gradient(*size), fmt), 100)
        assert max(result.size) == min(100, max(size))
        assert min(result.size) >= 1

    def test_a_small_picture_is_not_enlarged(self):
        picture = _gradient(50, 30)
        assert _difference(image_decode.fit_inside(encoded(picture, 'PNG'), 400), picture) == 0

    def test_a_damaged_file_raises(self):
        """The header is right but the data is cut: the caller hears about it."""
        data = encoded(_gradient(400, 260), 'PNG')
        with pytest.raises(OSError):
            image_decode.fit_inside(data[: len(data) // 2], 100)


class TestSharedMemory:
    def test_threads_never_hold_more_than_the_limit_together(self, monkeypatch):
        """Requests that arrive at once wait for one another when they would not fit together."""
        monkeypatch.setattr(image_decode, 'PICTURE_MEMORY_BYTES', 100)
        budget = image_decode._MemoryBudget()
        lock, held, highest = threading.Lock(), [0], [0]
        start = threading.Barrier(12)

        def _work(amount: int) -> None:
            start.wait()
            for _ in range(20):
                with budget.reserve(amount):
                    with lock:
                        held[0] += amount
                        highest[0] = max(highest[0], held[0])
                    time.sleep(0.0002)
                    with lock:
                        held[0] -= amount

        threads = [threading.Thread(target=_work, args=(amount,)) for amount in (10, 30, 60, 100) * 3]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=30)
        assert not any(thread.is_alive() for thread in threads)
        assert 60 <= highest[0] <= 100
        assert budget._used == 0

    def test_a_large_picture_is_not_overtaken(self, monkeypatch):
        """Once it waits for its turn, the small ones that come later wait behind it."""
        monkeypatch.setattr(image_decode, 'PICTURE_MEMORY_BYTES', 100)
        budget = image_decode._MemoryBudget()
        order: list[str] = []

        def _take(name: str, amount: int) -> None:
            with budget.reserve(amount):
                order.append(name)

        with budget.reserve(10):
            large = threading.Thread(target=_take, args=('large', 100))
            large.start()
            while not budget._turn.locked():
                time.sleep(0.001)
            small = threading.Thread(target=_take, args=('small', 10))
            small.start()
            time.sleep(0.05)
            assert order == []
        large.join(timeout=10)
        small.join(timeout=10)
        assert order == ['large', 'small']

    def test_memory_is_given_back_after_an_error(self):
        with pytest.raises(RuntimeError, match='stop'), image_decode.picture_memory(1000):
            raise RuntimeError('stop')
        assert image_decode._budget._used == 0

    def test_holding_memory_twice_is_an_error_not_a_deadlock(self):
        """A thread waiting for room while keeping some could block every other one for ever."""
        with image_decode.picture_memory(1000):
            with pytest.raises(RuntimeError, match='already reserved'), image_decode.picture_memory(1000):
                pass
        with image_decode.picture_memory(1000):
            pass  # usable again

    def test_an_amount_that_never_fits_is_refused_at_once(self):
        with pytest.raises(PictureTooLargeError), image_decode.picture_memory(image_decode.PICTURE_MEMORY_BYTES + 1):
            pass
