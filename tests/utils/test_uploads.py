"""Tests for utils.uploads: how large an uploaded file may be, and how it reaches the disk."""

import io
import os
import re
from pathlib import Path

import pytest
from PIL import Image
from werkzeug.datastructures import FileStorage

from tests.utils.picture_files import encoded, png_announcing
from utils import image_decode, uploads

_STATIC_JS = Path(uploads.__file__).resolve().parents[2] / 'static' / 'js'


def _upload(data: bytes) -> FileStorage:
    return FileStorage(io.BytesIO(data), filename='file')


def test_picture_is_stored_without_its_metadata(tmp_path):
    """The stored file is the picture, minus what the camera wrote about the place and itself."""
    exif = Image.Exif()
    exif[0x0110] = 'SECRET-CAMERA'
    data = encoded(Image.new('RGB', (30, 20), 'red'), 'JPEG', exif=exif.tobytes())
    path = tmp_path / 'u_1.jpg'
    uploads.store_upload(_upload(data), str(path), picture=True)
    assert b'SECRET-CAMERA' in data and b'SECRET-CAMERA' not in path.read_bytes()
    with Image.open(path) as stored:
        assert stored.size == (30, 20)
    assert os.listdir(tmp_path) == ['u_1.jpg']


def test_other_files_are_stored_as_received(tmp_path):
    path = tmp_path / 'u_1.pdf'
    uploads.store_upload(_upload(b'%PDF-1.4 content'), str(path), picture=False)
    assert path.read_bytes() == b'%PDF-1.4 content'
    assert os.listdir(tmp_path) == ['u_1.pdf']


@pytest.mark.parametrize('picture', [True, False])
def test_too_large_a_file_is_refused_before_it_is_read(tmp_path, monkeypatch, picture):
    """Both kinds share the limit; a file of exactly the limit passes."""
    data = encoded(Image.new('RGB', (30, 20), 'red'), 'PNG')
    monkeypatch.setattr(uploads, 'MAX_UPLOAD_BYTES', len(data))
    uploads.store_upload(_upload(data), str(tmp_path / 'fits.png'), picture=picture)
    with pytest.raises(uploads.FileTooLargeError):
        uploads.store_upload(_upload(data + b'x'), str(tmp_path / 'larger.png'), picture=picture)
    assert os.listdir(tmp_path) == ['fits.png']


@pytest.mark.parametrize(
    'data, error', [(png_announcing(20_000, 20_000), image_decode.PictureTooLargeError), (b'no picture', ValueError)]
)
def test_a_refused_picture_leaves_nothing(tmp_path, data, error):
    with pytest.raises(error):
        uploads.store_upload(_upload(data), str(tmp_path / 'u_1.png'), picture=True)
    assert os.listdir(tmp_path) == []
    assert image_decode._budget._used == 0


@pytest.mark.parametrize('picture', [True, False])
def test_a_write_that_fails_half_way_leaves_nothing(tmp_path, monkeypatch, picture):
    """A full disk must not leave a cut file behind, under the final name or another one."""
    monkeypatch.setattr(uploads.os, 'replace', lambda *_args: (_ for _ in ()).throw(OSError('disk full')))
    data = encoded(Image.new('RGB', (30, 20), 'red'), 'PNG')
    with pytest.raises(OSError, match='disk full'):
        uploads.store_upload(_upload(data), str(tmp_path / 'u_1.png'), picture=picture)
    assert os.listdir(tmp_path) == []


def test_remove_quietly_logs_what_it_cannot_remove(tmp_path, monkeypatch, caplog):
    """A file already gone is fine; another problem is logged, and never raised."""
    uploads.remove_quietly(str(tmp_path / 'missing'))
    warnings: list[str] = []
    monkeypatch.setattr(uploads.logger, 'warning', warnings.append)

    def _refuse(_path):
        raise PermissionError('locked')

    monkeypatch.setattr(uploads.os, 'remove', _refuse)
    uploads.remove_quietly(str(tmp_path / 'locked.jpg'))
    assert len(warnings) == 1 and 'locked.jpg' in warnings[0]


@pytest.mark.parametrize(
    'error, status, key',
    [
        (uploads.FileTooLargeError(), 413, 'upload.error_file_too_large'),
        (image_decode.PictureTooLargeError(), 413, 'upload.error_picture_too_large'),
        (ValueError(), 400, 'upload.error_picture_invalid'),
    ],
)
def test_each_refusal_has_a_translated_reason(error, status, key):
    """The key sent to the browser exists in the translations."""
    from utils.i18n_utils import I18nManager

    body, code = uploads.refusal(error)
    assert (code, body['error_key']) == (status, key)
    assert I18nManager('en').t(key, max_mb=100) != key


def test_the_browser_announces_the_same_limit():
    """The page refuses a file for the size the server would refuse it for."""
    declared = re.search(
        r'const MAX_UPLOAD_BYTES = ([\d* ]+);', (_STATIC_JS / 'api_helper.js').read_text(encoding='utf-8')
    )
    assert declared is not None
    product = 1
    for factor in declared.group(1).split('*'):
        product *= int(factor)
    assert product == uploads.MAX_UPLOAD_BYTES
