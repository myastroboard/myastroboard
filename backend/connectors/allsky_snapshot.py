"""The live picture of the AllSky camera, as the visitors of a public page see it.

Visitors never make the server call the camera: one copy is made at most once a minute for all of
them, and kept in memory. It is a smaller picture drawn again from its pixels, so nothing else the
camera wrote in the file goes out with it. What is printed on the picture itself stays: the admin
is told so next to the switch (App settings -> Configuration -> Public pages).
"""

import io
import threading
import time
from dataclasses import dataclass
from typing import Any

import requests

from connectors.allsky_connector import AllSkyConnector, read_from_camera
from utils import image_decode
from utils.logging_config import get_logger

logger = get_logger(__name__)

MIMETYPE = 'image/webp'
_MAX_SIDE = 1080
_QUALITY = 80
_MAX_BYTES = 20 * 1024 * 1024
_SECONDS = 10.0
# The camera is asked again after this long, whether it answered or not
_EVERY_SECONDS = 60.0
# Without a newer one, a picture is no longer shown as live after this long
_LIVE_SECONDS = 900.0


@dataclass(frozen=True)
class _Snapshot:
    source: tuple[Any, ...]
    data: bytes | None
    made_at: float
    asked_at: float


_latest: _Snapshot | None = None
_asking = threading.Lock()


def _source(camera: dict[str, Any]) -> tuple[Any, ...]:
    return tuple(str(camera.get(key) or '') for key in ('url', 'image_path', 'image_filename'))


def _picture(camera: dict[str, Any]) -> bytes | None:
    """The current picture of the camera, made smaller; None when there is none to show."""
    url = AllSkyConnector(camera).get_module_urls().get('live_image')
    if not url:
        return None
    try:
        answer = read_from_camera(url, timeout=5, seconds=_SECONDS, max_bytes=_MAX_BYTES)
        if answer.status_code != requests.codes.ok:
            return None
        output = io.BytesIO()
        image_decode.fit_inside(answer.content, _MAX_SIDE).save(output, format='WEBP', quality=_QUALITY, method=4)
        return output.getvalue()
    except (requests.RequestException, ValueError, OSError) as error:
        logger.debug(f'No AllSky picture for the public pages: {type(error).__name__}')
        return None


def _shown(snapshot: _Snapshot | None, source: tuple[Any, ...], now: float) -> bytes | None:
    if snapshot is None or snapshot.source != source or now - snapshot.made_at > _LIVE_SECONDS:
        return None
    return snapshot.data


def latest(camera: dict[str, Any]) -> bytes | None:
    """The WebP picture to show, None without a recent one. ``camera``: settings of the connector."""
    global _latest
    source, now = _source(camera), time.monotonic()
    known = _latest
    if known and known.source == source and now - known.asked_at < _EVERY_SECONDS:
        return _shown(known, source, now)
    # Whoever comes while the camera is being asked gets the previous picture at once
    if not _asking.acquire(blocking=False):
        return _shown(known, source, now)
    try:
        data, now = _picture(camera), time.monotonic()
        if data is None and known and known.source == source:
            _latest = _Snapshot(source, known.data, known.made_at, now)
        else:
            _latest = _Snapshot(source, data, now, now)
        return _shown(_latest, source, now)
    finally:
        _asking.release()


def clear() -> None:
    """Forget the picture (tests)."""
    global _latest
    _latest = None
