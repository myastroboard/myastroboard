"""Tests for utils.image_container: reading the structure of picture files."""

import struct

import pytest
from PIL import Image

from tests.utils.picture_files import JPEG_EOI, JPEG_SOI, encoded, jpeg_announcing, jpeg_segment, png_announcing
from utils import image_container as container


def _exif(entries: list[tuple[int, int, int, bytes]], order: str = '<') -> bytes:
    """An EXIF block with these ``(tag, type, count, 4 value bytes)`` entries."""
    mark = b'II*\x00' if order == '<' else b'MM\x00*'
    directory = struct.pack(f'{order}H', len(entries))
    for tag, kind, count, value in entries:
        directory += struct.pack(f'{order}HHI', tag, kind, count) + value
    return b'Exif\x00\x00' + mark + struct.pack(f'{order}I', 8) + directory + b'\x00' * 4


class TestExifOrientation:
    @pytest.mark.parametrize('order', ['<', '>'])
    @pytest.mark.parametrize('kind, code', [(3, 'H'), (4, 'I')])
    def test_is_read_in_both_byte_orders_and_integer_sizes(self, order, kind, code):
        """The tag is found after others, whatever the byte order of the camera."""
        value = struct.pack(f'{order}{code}', 6).ljust(4, b'\x00')
        payload = _exif([(0x010F, 2, 4, b'abc\x00'), (0x0112, kind, 1, value)], order)
        assert container.exif_orientation(payload) == 6
        assert container.exif_orientation(payload[6:]) == 6  # WebP stores the block without its prefix

    @pytest.mark.parametrize('orientation', range(1, 9))
    def test_agrees_with_pillow(self, orientation):
        """Same answer as Pillow on a block Pillow wrote (1, upright, needs nothing)."""
        exif = Image.Exif()
        exif[0x0112] = orientation
        exif[0x0110] = 'Camera'
        assert container.exif_orientation(exif.tobytes()) == (orientation if orientation > 1 else None)

    @pytest.mark.parametrize(
        'payload',
        [
            b'',
            b'Exif\x00\x00',
            b'Exif\x00\x00II*\x00',
            b'Exif\x00\x00II*\x00\xff\xff\xff\xff',
            b'Exif\x00\x00XX*\x00\x08\x00\x00\x00\x01\x00',
            _exif([]),
            _exif([(0x0112, 3, 2, b'\x06\x00\x06\x00')]),  # two values
            _exif([(0x0112, 2, 1, b'\x06\x00\x00\x00')]),  # a text
            _exif([(0x0112, 3, 1, b'\x09\x00\x00\x00')]),  # no such orientation
            _exif([(0x0112, 3, 1, b'\x06\x00\x00\x00')])[:-10],  # cut inside the entry
        ],
    )
    def test_anything_else_is_no_orientation(self, payload):
        """A damaged or odd block is the same as none, and never raises."""
        assert container.exif_orientation(payload) is None

    def test_other_tags_are_not_unpacked(self):
        """A tag announcing billions of values costs nothing: only the orientation is read."""
        payload = _exif([(0x0100, 5, 0xFFFFFFFF, b'\x08\x00\x00\x00'), (0x0112, 3, 1, b'\x03\x00\x00\x00')])
        assert container.exif_orientation(payload) == 3


class TestSegments:
    def test_jpeg_segments_cover_the_whole_file(self):
        """Put end to end, the segments are the file (nothing lost, nothing counted twice)."""
        data = encoded(Image.new('RGB', (64, 48), 'navy'), 'JPEG', progressive=True)
        rebuilt = JPEG_SOI + b''.join(data[start:end] for _marker, start, end in container.jpeg_segments(data))
        assert rebuilt == data

    def test_a_jpeg_made_of_too_many_segments_is_refused(self):
        """Hundreds of thousands of empty segments are no picture."""
        data = JPEG_SOI + b'\xff\xd0' * (container.MAX_SEGMENTS + 1) + JPEG_EOI
        with pytest.raises(ValueError, match='Too many'):
            list(container.jpeg_segments(data))

    def test_a_png_made_of_too_many_chunks_is_refused(self):
        data = container.PNG_SIGNATURE + b'\x00\x00\x00\x00abcd\x00\x00\x00\x00' * (container.MAX_SEGMENTS + 1)
        with pytest.raises(ValueError, match='Too many'):
            list(container.png_chunks(data))

    def test_a_webp_made_of_too_many_chunks_is_refused(self):
        data = b'RIFF\x00\x00\x00\x00WEBP' + b'abcd\x00\x00\x00\x00' * (container.MAX_SEGMENTS + 1)
        with pytest.raises(ValueError, match='Too many'):
            list(container.webp_chunks(data))


class TestLayouts:
    @pytest.mark.parametrize('size', [(64, 48), (301, 7), (1, 1)])
    def test_sizes_agree_with_pillow(self, size):
        """The size read from each header is the one of the decoded picture."""
        picture = Image.new('RGB', size, 'teal')
        jpeg = container.jpeg_layout(encoded(picture, 'JPEG'))
        assert (jpeg.width, jpeg.height) == size
        assert container.png_layout(encoded(picture, 'PNG'))[:2] == size
        assert container.gif_size(encoded(picture, 'GIF')) == size
        for params in ({'lossless': True}, {'lossless': False}, {'exif': _exif([(0x0112, 3, 1, b'\x06\x00\x00\x00')])}):
            assert container.webp_size(encoded(picture, 'WEBP', **params)) == size

    def test_jpeg_coding(self):
        """Progressive files, and those sending their colours one after the other, are recognised."""
        picture = Image.new('RGB', (64, 64), 'teal')
        baseline = container.jpeg_layout(encoded(picture, 'JPEG'))
        assert (baseline.whole_picture_buffered, baseline.scans) == (False, 1)
        assert baseline.sampling == ((2, 2), (1, 1), (1, 1))
        progressive = container.jpeg_layout(encoded(picture, 'JPEG', progressive=True))
        assert progressive.whole_picture_buffered and progressive.scans > 1
        assert container.jpeg_layout(jpeg_announcing(8, 8, scans=(1, 1, 1))).whole_picture_buffered

    def test_the_size_of_the_exif_block_is_counted(self):
        exif = jpeg_segment(0xE1, b'Exif\x00\x00' + b'x' * 994)
        data = jpeg_announcing(8, 8)
        assert container.jpeg_layout(JPEG_SOI + exif + data[2:]).exif_bytes == 1004

    @pytest.mark.parametrize(
        'data',
        [
            JPEG_SOI + JPEG_EOI,  # nothing in it
            jpeg_announcing(8, 8, frame=0xC3),  # lossless: no browser shows it
            jpeg_announcing(8, 8, scans=()),
            jpeg_announcing(8, 8, sampling=(0x02, 0x11, 0x11)),
            jpeg_announcing(8, 8, sampling=()),
            JPEG_SOI + jpeg_segment(0xC0, b'\x08\x00') + JPEG_EOI,
            JPEG_SOI + jpeg_segment(0xDA, b'\x01\x01\x00\x00\x3f\x00') + JPEG_EOI,  # a scan of nothing
            jpeg_announcing(8, 8)[:-2] + jpeg_announcing(9000, 9000)[2:],  # two sizes
        ],
    )
    def test_a_jpeg_that_makes_no_sense_is_refused(self, data):
        with pytest.raises(ValueError):
            container.jpeg_layout(data)

    @pytest.mark.parametrize(
        'reader, head',
        [
            (container.png_layout, png_announcing(4, 4)[:20]),
            (container.png_layout, png_announcing(4, 4).replace(b'IHDR', b'tEXt')),
            (container.webp_size, b'RIFF\x00\x00\x00\x00WEBPVP8X'),
            (container.webp_size, b'RIFF\x00\x00\x00\x00WEBPVP8L' + b'\x00' * 40),
            (container.webp_size, b'RIFF\x00\x00\x00\x00WEBPVP8 ' + b'\x00' * 40),
            (container.gif_size, b'GIF89a'),
        ],
    )
    def test_a_cut_or_odd_header_is_refused(self, reader, head):
        with pytest.raises(ValueError):
            reader(head)
