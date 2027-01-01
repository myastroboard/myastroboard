"""The AllSky picture of the public pages: one request to the camera a minute, whoever asks."""

import io
import threading
from types import SimpleNamespace

import pytest
import requests
from PIL import Image

from connectors import allsky_snapshot

CAMERA = {'enabled': True, 'url': 'http://camera.local', 'modules': {'live_image': True}}


def _jpeg(size=(3000, 2000)):
    exif = Image.Exif()
    exif[0x010F] = 'PrivateCam'
    buffer = io.BytesIO()
    Image.new('RGB', size, (5, 5, 20)).save(buffer, format='JPEG', exif=exif)
    return buffer.getvalue()


@pytest.fixture
def camera(monkeypatch):
    """A camera whose answers the test decides, and a clock it moves."""
    state = SimpleNamespace(now=1000.0, answer=SimpleNamespace(status_code=200, content=_jpeg()), asked=[])

    def _read(url, **options):
        state.asked.append((url, options))
        if isinstance(state.answer, Exception):
            raise state.answer
        return state.answer

    monkeypatch.setattr(allsky_snapshot, 'read_from_camera', _read)
    monkeypatch.setattr(
        allsky_snapshot,
        'AllSkyConnector',
        lambda _config: SimpleNamespace(get_module_urls=lambda: {'live_image': 'http://camera.local/image.jpg'}),
    )
    monkeypatch.setattr(allsky_snapshot.time, 'monotonic', lambda: state.now)
    allsky_snapshot.clear()
    yield state
    allsky_snapshot.clear()


def test_the_picture_is_made_smaller_and_loses_its_metadata(camera):
    data = allsky_snapshot.latest(CAMERA)
    assert b'PrivateCam' not in data
    with Image.open(io.BytesIO(data)) as image:
        assert image.format == 'WEBP'
        assert max(image.size) == 1080
    ((_url, options),) = camera.asked
    assert options['max_bytes'] <= 20 * 1024 * 1024
    assert options['seconds'] <= 10


def test_one_request_a_minute(camera):
    for _ in range(50):
        assert allsky_snapshot.latest(CAMERA)
    assert len(camera.asked) == 1
    camera.now += 61
    allsky_snapshot.latest(CAMERA)
    assert len(camera.asked) == 2


@pytest.mark.parametrize(
    'answer',
    [
        requests.ConnectionError('http://camera.local refused'),
        SimpleNamespace(status_code=500, content=b''),
        SimpleNamespace(status_code=200, content=b'<html>sign in</html>'),
    ],
    ids=['unreachable', 'error', 'not a picture'],
)
def test_a_camera_that_fails_is_not_asked_more_often(camera, answer):
    camera.answer = answer
    for _ in range(10):
        assert allsky_snapshot.latest(CAMERA) is None
    assert len(camera.asked) == 1


def test_the_last_picture_stays_for_a_while_then_it_is_no_longer_live(camera):
    first = allsky_snapshot.latest(CAMERA)
    camera.answer = requests.Timeout()
    camera.now += 120
    assert allsky_snapshot.latest(CAMERA) == first
    camera.now += 900
    assert allsky_snapshot.latest(CAMERA) is None


def test_another_camera_does_not_get_the_picture_of_the_first(camera):
    first = allsky_snapshot.latest(CAMERA)
    camera.answer = SimpleNamespace(status_code=404, content=b'')
    assert first
    assert allsky_snapshot.latest({**CAMERA, 'url': 'http://other.local'}) is None


def test_nobody_waits_for_the_camera_but_the_first(camera, monkeypatch):
    """A slow camera must not hold all the request threads of the server."""
    first = allsky_snapshot.latest(CAMERA)
    camera.now += 61
    asked, release = threading.Event(), threading.Event()

    def _slow(*_args, **_options):
        asked.set()
        release.wait(10)
        return camera.answer

    monkeypatch.setattr(allsky_snapshot, 'read_from_camera', _slow)
    slow = threading.Thread(target=allsky_snapshot.latest, args=(CAMERA,))
    slow.start()
    try:
        assert asked.wait(10)
        assert allsky_snapshot.latest(CAMERA) == first
    finally:
        release.set()
        slow.join(10)
