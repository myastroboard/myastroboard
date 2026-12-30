"""Tests for spaceflight_tracker.py - pure normaliser functions and helpers."""

import json
import os
import threading
import time
from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
import requests

from space import spaceflight_tracker
from tests.http_answers import HttpAnswer, answering

_JPEG = bytes.fromhex("ffd8ffe0") + b" jpeg"
_PNG = bytes.fromhex("89504e470d0a1a0a") + b" png"


def _picture(content):
    """An answer holding *content*."""
    return HttpAnswer(content)


def _age_file(path, seconds_old=3600):
    """Backdate a file's mtime so it falls outside the prune grace window."""
    past = time.time() - seconds_old
    os.utime(str(path), (past, past))


_cache_image = spaceflight_tracker._cache_image
_get = spaceflight_tracker._get
_normalise_astronaut = spaceflight_tracker._normalise_astronaut
_normalise_event = spaceflight_tracker._normalise_event
_normalise_expedition = spaceflight_tracker._normalise_expedition
_normalise_launch = spaceflight_tracker._normalise_launch
get_upcoming_launches = spaceflight_tracker.get_upcoming_launches
get_past_launches = spaceflight_tracker.get_past_launches
get_iss_crew = spaceflight_tracker.get_iss_crew
get_astronauts_in_space = spaceflight_tracker.get_astronauts_in_space
get_upcoming_space_events = spaceflight_tracker.get_upcoming_space_events
get_launch_vidurls = spaceflight_tracker.get_launch_vidurls
prune_image_cache = spaceflight_tracker.prune_image_cache
spaceflight_cache_images_intact = spaceflight_tracker.spaceflight_cache_images_intact


@contextmanager
def _no_cache():
    with patch("space.spaceflight_tracker._cache_image", side_effect=lambda url: url):
        yield


# ---------------------------------------------------------------------------
# _normalise_launch
# ---------------------------------------------------------------------------


class TestNormaliseLaunch:
    def _raw(self, **overrides):
        base = {
            "id": "abc-123",
            "name": "Falcon 9 | Starlink",
            "slug": "falcon-9-starlink",
            "net": "2026-07-01T12:00:00Z",
            "window_start": "2026-07-01T11:50:00Z",
            "window_end": "2026-07-01T12:30:00Z",
            "status": {"id": 1, "abbrev": "Go", "name": "Go for Launch", "description": "Go"},
            "rocket": {"configuration": {"full_name": "Falcon 9 Block 5", "family": "Falcon", "name": "Falcon 9"}},
            "mission": {
                "name": "Starlink 6-10",
                "type": "Communications",
                "description": "Batch",
                "orbit": {"abbrev": "LEO"},
            },
            "pad": {"name": "SLC-40", "location": {"name": "Cape Canaveral", "country_code": "USA"}},
            "launch_service_provider": {"name": "SpaceX", "abbrev": "SpX", "type": "Commercial"},
            "image": "https://example.com/img.jpg",
            "webcast_live": True,
            "vidURLs": [{"url": "https://youtube.com/watch?v=x"}],
        }
        base.update(overrides)
        return base

    def test_all_fields_mapped(self):
        with _no_cache():
            result = _normalise_launch(self._raw())
        assert result["id"] == "abc-123"
        assert result["name"] == "Falcon 9 | Starlink"
        assert result["status_abbrev"] == "Go"
        assert result["rocket_name"] == "Falcon 9 Block 5"
        assert result["rocket_family"] == "Falcon"
        assert result["mission_name"] == "Starlink 6-10"
        assert result["mission_type"] == "Communications"
        assert result["orbit"] == "LEO"
        assert result["pad_name"] == "SLC-40"
        assert result["pad_location_name"] == "Cape Canaveral"
        assert result["pad_location_country"] == "USA"
        assert result["agency_name"] == "SpaceX"
        assert result["agency_abbrev"] == "SpX"
        assert result["webcast_live"] is True

    def test_empty_raw(self):
        with _no_cache():
            result = _normalise_launch({})
        assert result["id"] is None
        assert result["name"] is None
        assert result["status_abbrev"] is None
        assert result["webcast_live"] is False

    def test_nested_none_values(self):
        raw = self._raw()
        raw["rocket"] = None
        raw["mission"] = None
        raw["pad"] = None
        raw["launch_service_provider"] = None
        raw["status"] = None
        with _no_cache():
            result = _normalise_launch(raw)
        assert result["rocket_name"] is None
        assert result["mission_name"] is None
        assert result["pad_name"] is None
        assert result["agency_name"] is None

    def test_image_as_dict(self):
        raw = self._raw()
        raw["image"] = {"image_url": "https://example.com/dict.jpg"}
        with _no_cache():
            result = _normalise_launch(raw)
        assert result["image_url"] == "https://example.com/dict.jpg"

    def test_video_url_from_vidurls(self):
        raw = self._raw()
        raw.pop("vidURL", None)
        raw["vidURLs"] = [{"url": "https://youtube.com/v/abc"}]
        with _no_cache():
            result = _normalise_launch(raw)
        assert result["video_url"] == "https://youtube.com/v/abc"

    def test_only_web_addresses_become_links(self):
        """The next video is used when the first address is not one of a web page."""
        raw = self._raw(vidURL="javascript:1", infoURL="data:text/html,x")
        raw["vidURLs"] = [{"url": "javascript:2"}, {"url": "https://example.com/live"}]
        with _no_cache():
            result = _normalise_launch(raw)
        assert result["video_url"] == "https://example.com/live"
        assert result["info_url"] is None


# ---------------------------------------------------------------------------
# _normalise_astronaut
# ---------------------------------------------------------------------------


class TestNormaliseAstronaut:
    def _raw(self, **overrides):
        base = {
            "id": 7,
            "name": "Samantha Cristoforetti",
            "nationality": "Italian",
            "agency": {"name": "ESA", "abbrev": "ESA"},
            "profile_image": "https://example.com/sam.jpg",
            "status": {"name": "Active"},
            "in_space": True,
            "time_in_space": "P365D",
            "bio": "Italian ESA astronaut.",
            "wiki": "https://en.wikipedia.org/wiki/Samantha_Cristoforetti",
        }
        base.update(overrides)
        return base

    def test_all_fields_mapped(self):
        with _no_cache():
            result = _normalise_astronaut(self._raw())
        assert result["id"] == 7
        assert result["name"] == "Samantha Cristoforetti"
        assert result["nationality"] == "Italian"
        assert result["agency_name"] == "ESA"
        assert result["agency_abbrev"] == "ESA"
        assert result["status"] == "Active"
        assert result["currently_in_space"] is True
        assert result["time_in_space"] == "P365D"

    def test_empty_raw(self):
        with _no_cache():
            result = _normalise_astronaut({})
        assert result["id"] is None
        assert result["name"] is None
        assert result["agency_name"] is None
        assert result["currently_in_space"] is None

    def test_no_agency(self):
        raw = self._raw()
        raw["agency"] = None
        with _no_cache():
            result = _normalise_astronaut(raw)
        assert result["agency_name"] is None
        assert result["agency_abbrev"] is None


# ---------------------------------------------------------------------------
# _normalise_expedition
# ---------------------------------------------------------------------------


class TestNormaliseExpedition:
    def _raw(self, **overrides):
        base = {
            "id": 71,
            "name": "Expedition 71",
            "start": "2024-03-04T00:00:00Z",
            "end": None,
            "spacestation": {"name": "International Space Station"},
            "crew": [
                {
                    "astronaut": {
                        "name": "Oleg Kononenko",
                        "nationality": "Russian",
                        "agency": {"name": "Roscosmos", "abbrev": "RFSA"},
                        "profile_image": "https://example.com/oleg.jpg",
                    },
                    "role": {"role": "Commander"},
                }
            ],
            "mission_patch": "https://example.com/patch.png",
            "wiki": "https://en.wikipedia.org/wiki/Expedition_71",
        }
        base.update(overrides)
        return base

    def test_all_fields_mapped(self):
        with _no_cache():
            result = _normalise_expedition(self._raw())
        assert result["id"] == 71
        assert result["name"] == "Expedition 71"
        assert result["start"] == "2024-03-04T00:00:00Z"
        assert result["station_name"] == "International Space Station"
        assert result["station_abbrev"] == "ISS"
        assert result["crew_count"] == 1
        assert result["crew"][0]["name"] == "Oleg Kononenko"
        assert result["crew"][0]["role"] == "Commander"
        assert result["crew"][0]["agency_abbrev"] == "RFSA"

    def test_empty_crew(self):
        raw = self._raw()
        raw["crew"] = []
        with _no_cache():
            result = _normalise_expedition(raw)
        assert result["crew_count"] == 0
        assert result["crew"] == []

    def test_crew_member_no_role(self):
        raw = self._raw()
        raw["crew"][0]["role"] = None
        with _no_cache():
            result = _normalise_expedition(raw)
        assert result["crew"][0]["role"] is None

    def test_empty_raw(self):
        with _no_cache():
            result = _normalise_expedition({})
        assert result["id"] is None
        assert result["crew_count"] == 0


# ---------------------------------------------------------------------------
# _normalise_event
# ---------------------------------------------------------------------------


class TestLinksOfOtherRecords:
    """Astronauts, expeditions and events carry links as well."""

    def test_only_web_addresses_become_links(self):
        with _no_cache():
            astronaut = _normalise_astronaut({"name": "A", "wiki": "javascript:1"})
            expedition = _normalise_expedition({"name": "E", "wiki": "javascript:1"})
            event = _normalise_event({"name": "V", "video_url": "javascript:1", "news_url": "file:///x"})
        assert astronaut["wiki_url"] is None
        assert expedition["wiki_url"] is None
        assert event["video_url"] is None
        assert event["news_url"] is None


class TestNormaliseEvent:
    def _raw(self, **overrides):
        base = {
            "id": 555,
            "name": "ISS Crew Rotation",
            "slug": "iss-crew-rotation",
            "type": {"name": "Docking"},
            "description": "Crew swap event.",
            "date": "2026-09-01T14:00:00Z",
            "location": "ISS",
            "video_url": "https://youtube.com/live",
            "webcast_live": True,
            "news_url": "https://nasa.gov/news",
            "programs": [{"name": "ISS"}, {"name": "Commercial Crew"}],
            "feature_image": "https://example.com/event.jpg",
        }
        base.update(overrides)
        return base

    def test_all_fields_mapped(self):
        result = _normalise_event(self._raw())
        assert result["id"] == 555
        assert result["name"] == "ISS Crew Rotation"
        assert result["type_name"] == "Docking"
        assert result["location"] == "ISS"
        assert result["webcast_live"] is True
        assert result["programs"] == ["ISS", "Commercial Crew"]

    def test_empty_programs(self):
        raw = self._raw()
        raw["programs"] = []
        result = _normalise_event(raw)
        assert result["programs"] == []

    def test_feature_image_as_dict(self):
        raw = self._raw()
        raw["feature_image"] = {"image_url": "https://example.com/dict_event.jpg"}
        with _no_cache():
            result = _normalise_event(raw)
        assert result["image_url"] == "https://example.com/dict_event.jpg"

    def test_image_is_served_by_this_server(self):
        """An event picture goes through the image cache, like those of launches and astronauts."""
        raw = self._raw()
        raw["feature_image"] = "https://example.com/event.jpg"
        with patch("space.spaceflight_tracker._cache_image", return_value="/api/spaceflight/img/a.jpg") as cache:
            result = _normalise_event(raw)
        assert result["image_url"] == "/api/spaceflight/img/a.jpg"
        cache.assert_called_once_with("https://example.com/event.jpg")

    def test_empty_raw(self):
        result = _normalise_event({})
        assert result["id"] is None
        assert result["type_name"] is None
        assert result["webcast_live"] is False
        assert result["programs"] == []


# ---------------------------------------------------------------------------
# prune_image_cache
# ---------------------------------------------------------------------------


class TestPruneImageCache:
    def test_no_dir_does_nothing(self, tmp_path):
        with patch("space.spaceflight_tracker._SPACEFLIGHT_IMAGES_DIR", str(tmp_path / "nonexistent")):
            prune_image_cache([])

    def test_removes_unreferenced_files(self, tmp_path):
        img_dir = tmp_path / "images"
        img_dir.mkdir()
        (img_dir / "old.jpg").write_bytes(b"data")
        (img_dir / "keep.jpg").write_bytes(b"data")
        _age_file(img_dir / "old.jpg")  # past the grace window so it is eligible for pruning

        with patch("space.spaceflight_tracker._SPACEFLIGHT_IMAGES_DIR", str(img_dir)):
            prune_image_cache(["/api/spaceflight/img/keep.jpg"])

        assert not (img_dir / "old.jpg").exists()
        assert (img_dir / "keep.jpg").exists()

    def test_grace_window_keeps_freshly_written_files(self, tmp_path):
        """A just-written orphan is kept: a parallel refresh may not yet reference it."""
        img_dir = tmp_path / "images"
        img_dir.mkdir()
        (img_dir / "fresh.jpg").write_bytes(b"data")  # mtime = now, inside the grace window

        with patch("space.spaceflight_tracker._SPACEFLIGHT_IMAGES_DIR", str(img_dir)):
            prune_image_cache([])

        assert (img_dir / "fresh.jpg").exists()

    def test_keeps_url_sidecar_of_in_use_image(self, tmp_path):
        """The .url recovery sidecar of an in-use image must not be pruned."""
        img_dir = tmp_path / "images"
        img_dir.mkdir()
        (img_dir / "keep.jpg").write_bytes(b"data")
        (img_dir / "keep.jpg.url").write_text("https://example/keep.jpg")
        _age_file(img_dir / "keep.jpg.url")

        with patch("space.spaceflight_tracker._SPACEFLIGHT_IMAGES_DIR", str(img_dir)):
            prune_image_cache(["/api/spaceflight/img/keep.jpg"])

        assert (img_dir / "keep.jpg").exists()
        assert (img_dir / "keep.jpg.url").exists()

    def test_keeps_all_referenced_files(self, tmp_path):
        img_dir = tmp_path / "images"
        img_dir.mkdir()
        (img_dir / "a.jpg").write_bytes(b"x")
        (img_dir / "b.jpg").write_bytes(b"x")

        with patch("space.spaceflight_tracker._SPACEFLIGHT_IMAGES_DIR", str(img_dir)):
            prune_image_cache(["/api/spaceflight/img/a.jpg", "/api/spaceflight/img/b.jpg"])

        assert (img_dir / "a.jpg").exists()
        assert (img_dir / "b.jpg").exists()

    def test_empty_active_list_removes_all(self, tmp_path):
        img_dir = tmp_path / "images"
        img_dir.mkdir()
        (img_dir / "orphan.jpg").write_bytes(b"x")
        _age_file(img_dir / "orphan.jpg")  # past the grace window

        with patch("space.spaceflight_tracker._SPACEFLIGHT_IMAGES_DIR", str(img_dir)):
            prune_image_cache([])

        assert not (img_dir / "orphan.jpg").exists()


# ---------------------------------------------------------------------------
# spaceflight_cache_images_intact
# ---------------------------------------------------------------------------


class TestSpaceflightCacheImagesIntact:
    def test_none_cache_returns_true(self):
        assert spaceflight_cache_images_intact(None) is True

    def test_empty_dict_returns_true(self):
        assert spaceflight_cache_images_intact({}) is True

    def test_no_image_paths_returns_true(self):
        data = {"results": [{"name": "Falcon 9", "status": "Go"}]}
        assert spaceflight_cache_images_intact(data) is True

    def test_present_image_returns_true(self, tmp_path):
        img_dir = tmp_path / "images"
        img_dir.mkdir()
        (img_dir / "abc.jpg").write_bytes(b"data")

        with patch("space.spaceflight_tracker._SPACEFLIGHT_IMAGES_DIR", str(img_dir)):
            data = {"image_url": "/api/spaceflight/img/abc.jpg"}
            assert spaceflight_cache_images_intact(data) is True

    def test_missing_image_returns_false(self, tmp_path):
        img_dir = tmp_path / "images"
        img_dir.mkdir()

        with patch("space.spaceflight_tracker._SPACEFLIGHT_IMAGES_DIR", str(img_dir)):
            data = {"image_url": "/api/spaceflight/img/missing.jpg"}
            assert spaceflight_cache_images_intact(data) is False

    def test_nested_list_structure(self, tmp_path):
        img_dir = tmp_path / "images"
        img_dir.mkdir()

        with patch("space.spaceflight_tracker._SPACEFLIGHT_IMAGES_DIR", str(img_dir)):
            data = {"results": [{"image_url": "/api/spaceflight/img/gone.jpg"}]}
            assert spaceflight_cache_images_intact(data) is False

    def test_non_spaceflight_url_ignored(self):
        data = {"image": "https://cdn.example.com/some.jpg", "news_url": "https://example.com/"}
        assert spaceflight_cache_images_intact(data) is True

    def test_picture_left_at_its_original_address_returns_false(self):
        """Data saved by an older version is refreshed, so that browsers stop loading it from there."""
        for key in ("image_url", "profile_image"):
            assert spaceflight_cache_images_intact({"results": [{key: "https://cdn.example.com/a.jpg"}]}) is False
            assert spaceflight_cache_images_intact({"results": [{key: None}]}) is True


# ---------------------------------------------------------------------------
# _cache_image
# ---------------------------------------------------------------------------


class TestCacheImage:
    def test_none_url_returns_none(self):
        result = _cache_image(None)
        assert result is None

    def test_empty_string_returns_empty(self):
        result = _cache_image("")
        assert result == ""

    @pytest.fixture
    def images(self, tmp_path, monkeypatch):
        """An image cache in a temporary directory, next to a picture host on the public Internet."""
        folder = tmp_path / "images"
        host = SimpleNamespace(folder=folder, address="93.184.216.34", requested=[], response=_picture(_JPEG))

        def answer(url, hooks=None, **_options):
            host.requested.append(url)
            if isinstance(host.response, Exception):
                raise host.response
            return host.response.deliver(url, hooks)

        monkeypatch.setattr(spaceflight_tracker, "_SPACEFLIGHT_IMAGES_DIR", str(folder))
        monkeypatch.setattr("socket.getaddrinfo", lambda *a, **kw: [(2, 1, 6, "", (host.address, 443))])
        monkeypatch.setattr("requests.get", answer)
        return host

    def _files(self, images):
        return sorted(path.name for path in images.folder.iterdir()) if images.folder.exists() else []

    def test_successful_download(self, images):
        """A new image is stored with its address next to it, and its local path returned."""
        result = _cache_image("https://example.com/test.jpg")
        name = result.removeprefix("/api/spaceflight/img/")
        assert name.endswith(".jpg")
        assert self._files(images) == [name, name + ".url"]
        assert (images.folder / name).read_bytes() == _JPEG
        assert (images.folder / (name + ".url")).read_text(encoding="utf-8") == "https://example.com/test.jpg"

    def test_already_cached_file_not_redownloaded(self, images):
        """If file already exists, no request is made."""
        first = _cache_image("https://example.com/cached.jpg")
        assert _cache_image("https://example.com/cached.jpg") == first
        assert images.requested == ["https://example.com/cached.jpg"]

    def test_unknown_extension_defaults_to_jpg(self, images):
        """Non-standard extension falls back to .jpg."""
        assert _cache_image("https://example.com/image.bmp").endswith(".jpg")

    def test_png_extension_preserved(self, images):
        images.response = _picture(_PNG)
        assert _cache_image("https://example.com/image.png").endswith(".png")

    @pytest.mark.parametrize(
        "content",
        [_JPEG, _PNG, b"GIF89a...", b"RIFF" + bytes(4) + b"WEBPVP8 ", bytes(4) + b"ftypavif" + bytes(8)],
        ids=["jpeg", "png", "gif", "webp", "avif"],
    )
    def test_picture_formats(self, images, content):
        """The formats Launch Library serves are stored, whatever the extension says."""
        images.response = _picture(content)
        assert _cache_image("https://example.com/image.jpg") is not None

    @pytest.mark.parametrize(
        "content", [b"", b"<html></html>", b"<svg xmlns='http://www.w3.org/2000/svg'/>", b"RIFF" + bytes(4) + b"WAVE"]
    )
    def test_answer_that_is_not_a_picture_is_not_stored(self, images, content):
        images.response = _picture(content)
        assert _cache_image("https://example.com/image.jpg") is None
        assert self._files(images) == []

    def test_picture_that_is_too_large_is_not_stored(self, images, monkeypatch):
        """Past the limit the download is given up, and nothing of it is kept."""
        monkeypatch.setattr(spaceflight_tracker, "_MAX_IMAGE_BYTES", 100)
        images.response = _picture(_JPEG.ljust(101, b"x"))
        assert _cache_image("https://example.com/image.jpg") is None
        assert self._files(images) == []
        assert images.response.closed

    def test_failed_download_returns_none(self, images):
        """Without its picture the card is shown without one: the browser never goes and gets it."""
        images.response = requests.RequestException("timeout")
        assert _cache_image("https://example.com/fail.jpg") is None
        assert self._files(images) == []

    @pytest.mark.parametrize("address", ["192.168.1.1", "127.0.0.1", "169.254.169.254", "fd00::1"])
    def test_address_of_the_local_network_is_not_contacted(self, images, address):
        images.address = address
        assert _cache_image("https://example.com/image.jpg") is None
        assert images.requested == []

    @pytest.mark.parametrize(
        "url", ["http://example.com/a.jpg", "https://example.com:8443/a.jpg", "file:///etc/passwd", "a.jpg"]
    )
    def test_address_that_is_not_plain_https_is_not_contacted(self, images, url):
        assert _cache_image(url) is None
        assert images.requested == []

    def test_folder_that_cannot_be_created_returns_none(self, images):
        with patch("os.makedirs", side_effect=OSError("permission denied")):
            assert _cache_image("https://example.com/img.png") is None

    def test_failed_write_leaves_no_file(self, images, monkeypatch):
        """The picture appears complete or not at all."""
        monkeypatch.setattr(spaceflight_tracker.os, "replace", MagicMock(side_effect=OSError("disk full")))
        assert _cache_image("https://example.com/img.png") is None
        assert self._files(images) == []

    def test_picture_stored_meanwhile_by_another_download(self, images, monkeypatch):
        """Windows refuses to replace a file in use: the picture is there, so it is used."""

        def refused(source, target):
            with open(target, "wb") as handle:
                handle.write(_JPEG)
            raise PermissionError(5, "Access is denied")

        monkeypatch.setattr(spaceflight_tracker.os, "replace", refused)
        name = _cache_image("https://example.com/img.jpg").removeprefix("/api/spaceflight/img/")
        assert self._files(images) == [name, name + ".url"]


# ---------------------------------------------------------------------------
# _get (HTTP helper with backoff)
# ---------------------------------------------------------------------------


class TestGet:
    def setup_method(self):
        """Clear backoff dict and isolate from disk state before each test."""
        spaceflight_tracker._backoff_until.clear()
        self._patcher_load = patch("space.spaceflight_tracker._load_backoff_state", return_value={})
        self._patcher_save = patch("space.spaceflight_tracker._save_backoff_state")
        self._patcher_load.start()
        self._patcher_save.start()

    def teardown_method(self):
        self._patcher_load.stop()
        self._patcher_save.stop()
        spaceflight_tracker._backoff_until.clear()

    def test_successful_get_returns_json(self):
        mock_resp = MagicMock()
        mock_resp.json.return_value = {"count": 1, "results": []}
        with patch("space.spaceflight_tracker._load_backoff_state", return_value={}):
            with patch("space.spaceflight_tracker._save_backoff_state"):
                with patch("requests.get", return_value=mock_resp):
                    result = _get("/launch/upcoming/", params={"limit": 5})
        assert result == {"count": 1, "results": []}

    def test_backoff_active_returns_none(self):
        """While a path is backed off, no request is made to it."""
        spaceflight_tracker._backoff_until["/launch/upcoming/"] = time.time() + 3600
        with patch("requests.get") as mock_get:
            result = _get("/launch/upcoming/")
        mock_get.assert_not_called()
        assert result is None

    def test_expired_backoff_cleared_and_request_made(self):
        """Expired backoff should be cleared and request made."""
        spaceflight_tracker._backoff_until["/test/"] = time.time() - 1  # already expired
        mock_resp = MagicMock()
        mock_resp.json.return_value = {"ok": True}
        with patch("requests.get", return_value=mock_resp):
            result = _get("/test/")
        assert result == {"ok": True}
        assert "/test/" not in spaceflight_tracker._backoff_until

    def test_timeout_exception_sets_backoff(self):
        with patch("requests.get", side_effect=requests.exceptions.Timeout()):
            result = _get("/timeout/")
        assert result is None
        assert spaceflight_tracker._backoff_until.get("/timeout/", 0) > time.time()

    def test_http_429_stops_every_call_to_the_api(self):
        """The quota is one for the whole API: another path is not asked either while it recovers."""
        mock_exc_resp = MagicMock()
        mock_exc_resp.status_code = 429
        mock_exc_resp.headers = {"Retry-After": "120"}
        exc = requests.exceptions.HTTPError(response=mock_exc_resp)
        with patch("requests.get", side_effect=exc):
            result = _get("/rate-limited/")
        assert result is None
        remaining = spaceflight_tracker._backoff_until[spaceflight_tracker._WHOLE_API] - time.time()
        assert 60 < remaining <= 120
        with patch("requests.get") as mock_get:
            assert _get("/another/") is None
        mock_get.assert_not_called()

    @pytest.mark.parametrize("headers", [{}, {"Retry-After": "Wed, 21 Oct 2026 07:28:00 GMT"}, {"Retry-After": ""}])
    def test_http_429_without_a_number_of_seconds(self, headers):
        """Without a delay it can read, the longest one applies."""
        mock_exc_resp = MagicMock()
        mock_exc_resp.status_code = 429
        mock_exc_resp.headers = headers
        exc = requests.exceptions.HTTPError(response=mock_exc_resp)
        with patch("requests.get", side_effect=exc):
            result = _get("/rate-limited2/")
        assert result is None
        remaining = spaceflight_tracker._backoff_until[spaceflight_tracker._WHOLE_API] - time.time()
        assert remaining == pytest.approx(spaceflight_tracker._BACKOFF_TTL, abs=5)

    @pytest.mark.parametrize("delay, applied", [("0", 60), ("-5", 60), ("999999999", 3600)])
    def test_http_429_delay_stays_within_bounds(self, delay, applied):
        """The delay asked for is followed between one minute and one hour."""
        exc = requests.exceptions.HTTPError(response=MagicMock(status_code=429, headers={"Retry-After": delay}))
        with patch("requests.get", side_effect=exc):
            _get("/rate-limited3/")
        remaining = spaceflight_tracker._backoff_until[spaceflight_tracker._WHOLE_API] - time.time()
        assert remaining == pytest.approx(applied, abs=5)

    @pytest.mark.parametrize("content", [b"[]", b"null", b"3", b"<html>", b"[" * 100_000])
    def test_answer_that_is_not_an_object_sets_backoff(self, content):
        """Anything but a JSON object is a failure like any other."""
        with patch("requests.get", answering(HttpAnswer(content))):
            assert _get("/not-an-object/") is None
        assert spaceflight_tracker._backoff_until["/not-an-object/"] > time.time()

    def test_answer_that_is_too_large_sets_backoff(self, monkeypatch):
        """An answer past the size limit is not kept."""
        monkeypatch.setattr(spaceflight_tracker, "_ANSWER_MAX_BYTES", 100)
        with patch("requests.get", answering(HttpAnswer({"results": ["x" * 100]}))):
            assert _get("/too-large/") is None
        assert spaceflight_tracker._backoff_until["/too-large/"] > time.time()

    def test_http_500_sets_short_backoff(self):
        mock_exc_resp = MagicMock()
        mock_exc_resp.status_code = 500
        exc = requests.exceptions.HTTPError(response=mock_exc_resp)
        with patch("requests.get", side_effect=exc):
            result = _get("/server-error/")
        assert result is None
        assert "/server-error/" in spaceflight_tracker._backoff_until

    def test_generic_exception_sets_backoff(self):
        with patch("requests.get", side_effect=RuntimeError("network down")):
            result = _get("/generic-fail/")
        assert result is None
        assert "/generic-fail/" in spaceflight_tracker._backoff_until

    def test_success_clears_stale_backoff(self):
        """A successful request clears any prior backoff for that path."""
        spaceflight_tracker._backoff_until["/clean/"] = time.time() - 1  # expired
        mock_resp = MagicMock()
        mock_resp.json.return_value = {}
        with patch("requests.get", return_value=mock_resp):
            _get("/clean/")
        assert "/clean/" not in spaceflight_tracker._backoff_until


# ---------------------------------------------------------------------------
# Public fetch functions
# ---------------------------------------------------------------------------


class TestGetUpcomingLaunches:
    def setup_method(self):
        spaceflight_tracker._backoff_until.clear()

    def test_returns_none_when_api_fails(self):
        with patch("space.spaceflight_tracker._get", return_value=None):
            result = get_upcoming_launches()
        assert result is None

    def test_normalises_results(self):
        raw = {
            "count": 1,
            "results": [
                {
                    "id": "abc",
                    "name": "Test Launch",
                    "status": {"abbrev": "Go"},
                    "rocket": {"configuration": {"full_name": "Falcon 9"}},
                    "mission": {},
                    "pad": {"location": {}},
                    "launch_service_provider": {},
                    "image": None,
                }
            ],
        }
        with _no_cache():
            with patch("space.spaceflight_tracker._get", return_value=raw):
                result = get_upcoming_launches(limit=5)
        assert result["count"] == 1
        assert len(result["results"]) == 1
        assert result["results"][0]["name"] == "Test Launch"
        assert "fetched_at" in result

    def test_empty_results_list(self):
        with _no_cache():
            with patch("space.spaceflight_tracker._get", return_value={"count": 0, "results": []}):
                result = get_upcoming_launches()
        assert result["count"] == 0
        assert result["results"] == []


class TestGetPastLaunches:
    def setup_method(self):
        spaceflight_tracker._backoff_until.clear()

    def test_returns_none_when_api_fails(self):
        with patch("space.spaceflight_tracker._get", return_value=None):
            assert get_past_launches() is None

    def test_normalises_results(self):
        raw = {
            "count": 2,
            "results": [
                {
                    "id": "x",
                    "name": "Past 1",
                    "status": {},
                    "rocket": {"configuration": {}},
                    "mission": {},
                    "pad": {"location": {}},
                    "launch_service_provider": {},
                    "image": None,
                },
                {
                    "id": "y",
                    "name": "Past 2",
                    "status": {},
                    "rocket": {"configuration": {}},
                    "mission": {},
                    "pad": {"location": {}},
                    "launch_service_provider": {},
                    "image": None,
                },
            ],
        }
        with _no_cache():
            with patch("space.spaceflight_tracker._get", return_value=raw):
                result = get_past_launches(limit=10)
        assert result["count"] == 2
        assert len(result["results"]) == 2


class TestGetIssCrew:
    def setup_method(self):
        spaceflight_tracker._backoff_until.clear()

    def test_returns_none_when_api_fails(self):
        with patch("space.spaceflight_tracker._get", return_value=None):
            assert get_iss_crew() is None

    def test_empty_expeditions(self):
        with patch("space.spaceflight_tracker._get", return_value={"results": []}):
            result = get_iss_crew()
        assert result["expeditions"] == []
        assert "fetched_at" in result

    def test_returns_active_expeditions(self):
        list_response = {
            "results": [
                {
                    "id": 71,
                    "name": "Expedition 71",
                    "start": "2024-03-04T00:00:00Z",
                    "end": None,
                    "spacestation": {"name": "International Space Station"},
                    "crew": [],  # list endpoint omits crew
                    "mission_patch": None,
                    "wiki": None,
                },
                {
                    "id": 12,
                    "name": "Shenzhou 19",
                    "start": "2024-10-30T00:00:00Z",
                    "end": None,
                    "spacestation": {"name": "Tiangong space station"},
                    "crew": [],
                    "mission_patch": None,
                    "wiki": None,
                },
                {
                    "id": 70,
                    "name": "Expedition 70",
                    "start": "2023-09-27T00:00:00Z",
                    "end": "2024-03-04T00:00:00Z",  # ended - should be excluded
                    "spacestation": {"name": "International Space Station"},
                    "crew": [],
                    "mission_patch": None,
                    "wiki": None,
                },
            ]
        }
        detail_71 = {
            "id": 71,
            "name": "Expedition 71",
            "start": "2024-03-04T00:00:00Z",
            "end": None,
            "spacestation": {"name": "International Space Station"},
            "crew": [
                {
                    "astronaut": {
                        "name": "Test Astronaut",
                        "nationality": "American",
                        "agency": {"name": "NASA", "abbrev": "NASA"},
                        "profile_image": None,
                    },
                    "role": {"role": "Commander"},
                }
            ],
            "mission_patch": None,
            "wiki": None,
        }
        detail_12 = {
            "id": 12,
            "name": "Shenzhou 19",
            "start": "2024-10-30T00:00:00Z",
            "end": None,
            "spacestation": {"name": "Tiangong space station"},
            "crew": [],
            "mission_patch": None,
            "wiki": None,
        }

        def _mock_get(path, params=None):
            if path == "/expedition/":
                return list_response
            if path == "/expedition/71/":
                return detail_71
            if path == "/expedition/12/":
                return detail_12
            return None

        with _no_cache():
            with patch("space.spaceflight_tracker._get", side_effect=_mock_get):
                result = get_iss_crew()
        assert len(result["expeditions"]) == 2
        assert result["expeditions"][0]["name"] == "Expedition 71"
        assert result["expeditions"][0]["station_abbrev"] == "ISS"
        assert result["expeditions"][0]["crew_count"] == 1
        assert result["expeditions"][1]["station_abbrev"] == "CSS"
        assert "fetched_at" in result

    def test_skips_detail_fetch_when_crew_already_present(self):
        """When the list endpoint already includes crew, no detail request is made."""
        list_response = {
            "results": [
                {
                    "id": 71,
                    "name": "Expedition 71",
                    "start": "2024-03-04T00:00:00Z",
                    "end": None,
                    "spacestation": {"name": "International Space Station"},
                    "crew": [
                        {
                            "astronaut": {
                                "name": "Test Astronaut",
                                "nationality": "American",
                                "agency": {"name": "NASA", "abbrev": "NASA"},
                                "profile_image": None,
                            },
                            "role": {"role": "Commander"},
                        }
                    ],
                    "mission_patch": None,
                    "wiki": None,
                },
            ]
        }

        def _mock_get(path, params=None):
            if path == "/expedition/":
                return list_response
            raise AssertionError(f"detail endpoint should not be called: {path}")

        with _no_cache():
            with patch("space.spaceflight_tracker._get", side_effect=_mock_get):
                result = get_iss_crew()
        assert len(result["expeditions"]) == 1
        assert result["expeditions"][0]["crew_count"] == 1

    def test_falls_back_to_list_entry_when_detail_fetch_fails(self):
        """When the detail endpoint returns nothing, the original list entry is used as-is."""
        list_response = {
            "results": [
                {
                    "id": 71,
                    "name": "Expedition 71",
                    "start": "2024-03-04T00:00:00Z",
                    "end": None,
                    "spacestation": {"name": "International Space Station"},
                    "crew": [],
                    "mission_patch": None,
                    "wiki": None,
                },
            ]
        }

        def _mock_get(path, params=None):
            if path == "/expedition/":
                return list_response
            if path == "/expedition/71/":
                return None
            return None

        with _no_cache():
            with patch("space.spaceflight_tracker._get", side_effect=_mock_get):
                result = get_iss_crew()
        assert len(result["expeditions"]) == 1
        assert result["expeditions"][0]["name"] == "Expedition 71"
        assert result["expeditions"][0]["crew_count"] == 0


class TestGetAstronautsInSpace:
    def setup_method(self):
        spaceflight_tracker._backoff_until.clear()

    def test_returns_none_when_api_fails(self):
        with patch("space.spaceflight_tracker._get", return_value=None):
            assert get_astronauts_in_space() is None

    def test_normalises_astronauts(self):
        raw = {
            "count": 1,
            "results": [
                {
                    "id": 7,
                    "name": "Test Astronaut",
                    "nationality": "American",
                    "agency": {"name": "NASA", "abbrev": "NASA"},
                    "profile_image": None,
                    "status": {"name": "Active"},
                    "in_space": True,
                    "time_in_space": "P100D",
                    "bio": "Bio text",
                    "wiki": None,
                }
            ],
        }
        with _no_cache():
            with patch("space.spaceflight_tracker._get", return_value=raw):
                result = get_astronauts_in_space()
        assert result["count"] == 1
        assert result["results"][0]["name"] == "Test Astronaut"


class TestGetUpcomingSpaceEvents:
    def setup_method(self):
        spaceflight_tracker._backoff_until.clear()

    def test_returns_none_when_api_fails(self):
        with patch("space.spaceflight_tracker._get", return_value=None):
            assert get_upcoming_space_events() is None

    def test_normalises_events(self):
        raw = {
            "count": 1,
            "results": [
                {
                    "id": 100,
                    "name": "ISS Docking",
                    "slug": "iss-docking",
                    "type": {"name": "Docking"},
                    "description": "Docking event",
                    "date": "2026-10-01T10:00:00Z",
                    "location": "ISS",
                    "video_url": None,
                    "webcast_live": False,
                    "news_url": None,
                    "programs": [],
                    "feature_image": None,
                }
            ],
        }
        with patch("space.spaceflight_tracker._get", return_value=raw):
            result = get_upcoming_space_events(limit=5)
        assert result["count"] == 1
        assert result["results"][0]["name"] == "ISS Docking"


# ---------------------------------------------------------------------------
# get_launch_vidurls (cached, sorted)
# ---------------------------------------------------------------------------


class TestGetLaunchVidurls:
    def setup_method(self):
        spaceflight_tracker._backoff_until.clear()
        spaceflight_tracker._vidurls_cache.clear()

    def test_returns_empty_list_when_api_fails(self):
        with patch("space.spaceflight_tracker._get", return_value=None):
            result = get_launch_vidurls("launch-abc")
        assert result == []

    def test_returns_sorted_results_youtube_first(self):
        raw = {
            "vidURLs": [
                {
                    "url": "https://vimeo.com/video",
                    "title": "Vimeo",
                    "source": "vimeo",
                    "publisher": "Pub",
                    "type": {"name": "Live"},
                    "priority": 10,
                },
                {
                    "url": "https://www.youtube.com/watch?v=abc",
                    "title": "YT",
                    "source": "youtube",
                    "publisher": "SpX",
                    "type": {"name": "Live"},
                    "priority": 5,
                },
            ]
        }
        with patch("space.spaceflight_tracker._get", return_value=raw):
            result = get_launch_vidurls("launch-123")
        assert result[0]["url"] == "https://www.youtube.com/watch?v=abc"

    def test_a_malformed_video_url_is_kept_and_sorted_after_youtube(self):
        """A URL urlparse cannot read (an unclosed IPv6 bracket) is not YouTube: it is kept, after it."""
        raw = {
            "vidURLs": [
                {"url": "https://[::1/stream", "title": "Broken", "priority": 99},
                {"url": "https://youtube.com/watch?v=x", "title": "YT", "priority": 1},
            ]
        }
        with patch("space.spaceflight_tracker._get", return_value=raw):
            result = get_launch_vidurls("launch-malformed")
        assert [v["title"] for v in result] == ["YT", "Broken"]

    def test_cached_result_returned_without_api_call(self):
        spaceflight_tracker._vidurls_cache.put(
            "cached-id", {"data": [{"url": "https://example.com", "title": "Test"}], "ts": time.time()}
        )
        with patch("space.spaceflight_tracker._get") as mock_get:
            result = get_launch_vidurls("cached-id")
        mock_get.assert_not_called()
        assert result[0]["url"] == "https://example.com"

    def test_expired_cache_refetched(self):
        spaceflight_tracker._vidurls_cache.put(
            "old-id", {"data": [{"url": "https://old.com"}], "ts": time.time() - 9999}
        )
        raw = {
            "vidURLs": [
                {
                    "url": "https://new.com",
                    "title": "New",
                    "source": "x",
                    "publisher": "y",
                    "type": {"name": "Live"},
                    "priority": 1,
                }
            ]
        }
        with patch("space.spaceflight_tracker._get", return_value=raw):
            result = get_launch_vidurls("old-id")
        assert result[0]["url"] == "https://new.com"

    def test_vidurls_without_url_filtered(self):
        raw = {
            "vidURLs": [
                {"url": None, "title": "No URL"},
                {"url": "javascript:1", "title": "Not a web page"},
                {
                    "url": "https://example.com/v",
                    "title": "Valid",
                    "source": "x",
                    "publisher": "y",
                    "type": {"name": "Live"},
                    "priority": 0,
                },
            ]
        }
        with patch("space.spaceflight_tracker._get", return_value=raw):
            result = get_launch_vidurls("filter-id")
        assert len(result) == 1
        assert result[0]["url"] == "https://example.com/v"

    def test_empty_vidurls(self):
        raw = {"vidURLs": []}
        with patch("space.spaceflight_tracker._get", return_value=raw):
            result = get_launch_vidurls("empty-id")
        assert result == []

    def test_no_vidurls_key(self):
        raw = {}
        with patch("space.spaceflight_tracker._get", return_value=raw):
            result = get_launch_vidurls("nokey-id")
        assert result == []

    def test_youtube_com_without_www_also_sorted_first(self):
        raw = {
            "vidURLs": [
                {
                    "url": "https://vimeo.com/v",
                    "title": "V",
                    "source": "vimeo",
                    "publisher": "x",
                    "type": {"name": "Live"},
                    "priority": 100,
                },
                {
                    "url": "https://youtube.com/watch?v=xyz",
                    "title": "YT bare",
                    "source": "youtube",
                    "publisher": "y",
                    "type": None,
                    "priority": 1,
                },
            ]
        }
        with patch("space.spaceflight_tracker._get", return_value=raw):
            result = get_launch_vidurls("bare-yt-id")
        assert result[0]["url"].startswith("https://youtube.com/")

    @pytest.mark.parametrize(
        "videos",
        [
            "https://example.com/v",
            {"url": "https://example.com/v"},
            [None, 3, "https://example.com/v", {"url": 3}, {"url": "https://example.com/v", "type": "Live"}],
        ],
    )
    def test_videos_of_another_form_are_left_out(self, videos):
        with patch("space.spaceflight_tracker._get", return_value={"vidURLs": videos}):
            assert get_launch_vidurls("odd-id") == []

    def test_priority_that_is_not_a_number_counts_as_none(self):
        """Videos are sorted whatever the type of their priority."""
        videos = [
            {"url": "https://example.com/a", "priority": "high"},
            {"url": "https://example.com/b", "priority": 2},
            {"url": "https://example.com/c", "priority": None},
        ]
        with patch("space.spaceflight_tracker._get", return_value={"vidURLs": videos}):
            result = get_launch_vidurls("priorities-id")
        assert [(video["url"][-1], video["priority"]) for video in result] == [("b", 2), ("a", 0), ("c", 0)]

    def test_the_cache_keeps_a_limited_number_of_launches(self):
        with patch("space.spaceflight_tracker._get", return_value={"vidURLs": []}):
            for index in range(200):
                get_launch_vidurls(f"launch-{index}")
        assert len(spaceflight_tracker._vidurls_cache) == 50

    def test_simultaneous_requests_make_one_call_to_the_api(self):
        """Pages that ask for the same launch at the same time share one answer."""
        start = threading.Barrier(6)
        calls, results = [], []

        def slow_get(path, params=None):
            calls.append(path)
            time.sleep(0.05)
            return {"vidURLs": [{"url": "https://example.com/v"}]}

        def ask():
            start.wait()
            results.append(get_launch_vidurls("shared-id"))

        with patch("space.spaceflight_tracker._get", side_effect=slow_get):
            threads = [threading.Thread(target=ask) for _ in range(6)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()
        assert calls == ["/launch/shared-id/"]
        assert [result[0]["url"] for result in results] == ["https://example.com/v"] * 6

    def test_a_request_does_not_wait_forever_for_another_one(self, monkeypatch):
        """While the API is slow to answer someone else, the page goes without the videos."""
        monkeypatch.setattr(spaceflight_tracker, "_REQUEST_TIMEOUT", 0.05)
        with spaceflight_tracker._VIDURLS_LOCK, patch("space.spaceflight_tracker._get") as mock_get:
            assert get_launch_vidurls("waiting-id") == []
        mock_get.assert_not_called()


class TestIsLiveLaunch:
    LAUNCHES = {
        "upcoming": {"results": [{"id": "live", "webcast_live": True}, {"id": "later", "webcast_live": False}]},
        "past": {"results": [{"id": "just-launched", "webcast_live": True}]},
    }

    @pytest.mark.parametrize(
        "launch_id, live", [("live", True), ("just-launched", True), ("later", False), ("unknown", False)]
    )
    def test_only_a_listed_launch_being_broadcast(self, launch_id, live):
        assert spaceflight_tracker.is_live_launch(self.LAUNCHES, launch_id) is live

    @pytest.mark.parametrize("launches", [None, {}, {"upcoming": None}, {"past": {"results": None}}])
    def test_without_launches_none_is_live(self, launches):
        assert spaceflight_tracker.is_live_launch(launches, "live") is False


class TestUnexpectedRecords:
    """The lists of the API are shown even when some of their records are not what they should be."""

    FETCHES = [get_upcoming_launches, get_past_launches, get_astronauts_in_space, get_upcoming_space_events]
    ODD_RECORDS = [None, 3, "text", [], {"status": "Go", "agency": "NASA", "type": 3}]

    @pytest.mark.parametrize("fetch", FETCHES)
    def test_records_of_another_form_are_left_out(self, fetch):
        """The good record of the list stays; the others do not stop it."""
        good = {"id": 7, "name": "Good"}
        with (
            _no_cache(),
            patch("space.spaceflight_tracker._get", return_value={"count": 6, "results": [*self.ODD_RECORDS, good]}),
        ):
            assert [record["name"] for record in fetch()["results"]] == ["Good"]

    @pytest.mark.parametrize("fetch", FETCHES)
    @pytest.mark.parametrize("results", [ODD_RECORDS, "text", {"a": 1}, 5])
    def test_nothing_usable_is_a_failure(self, fetch, results):
        """The caller then keeps the list it already has."""
        with _no_cache(), patch("space.spaceflight_tracker._get", return_value={"results": results}):
            assert fetch() is None

    @pytest.mark.parametrize("fetch", FETCHES)
    def test_values_are_plain_and_of_a_limited_size(self, fetch):
        """What the pages receive is text, numbers, booleans or nothing."""
        record = {"id": {"nested": 1}, "name": "x" * 100_000, "date": ["a"], "net": float("nan"), "slug": 1e999}
        with (
            _no_cache(),
            patch("space.spaceflight_tracker._get", return_value={"count": ["many"], "results": [record] * 1000}),
        ):
            answer = fetch()
        assert answer["count"] is None
        assert len(answer["results"]) == 100
        assert answer["results"][0]["id"] is None
        assert len(answer["results"][0]["name"]) == 5000
        json.dumps(answer, allow_nan=False)
        assert all(
            value is None or isinstance(value, (str, int, float, bool, list)) for value in answer["results"][0].values()
        )

    def test_crew_of_another_form(self):
        """An expedition is kept with the crew members that can be read."""
        expeditions = [
            None,
            "text",
            {"id": 1, "name": "Odd", "spacestation": "ISS"},
            {"id": 2, "name": "Good", "crew": [None, {"astronaut": "x"}, {"astronaut": {"name": "Ada"}, "role": None}]},
        ]
        with (
            _no_cache(),
            patch("space.spaceflight_tracker._get", side_effect=[{"results": expeditions}, None]) as mock_get,
        ):
            answer = get_iss_crew()
        assert [(exp["name"], [member["name"] for member in exp["crew"]]) for exp in answer["expeditions"]] == [
            ("Good", ["Ada"])
        ]
        assert [call.args[0] for call in mock_get.call_args_list] == ["/expedition/", "/expedition/1/"]

    def test_only_the_first_expeditions_are_asked_for_in_detail(self):
        """Each expedition without a crew costs a call: their number does not follow the answer."""
        expeditions = [{"id": index, "name": str(index)} for index in range(50)]
        with _no_cache(), patch("space.spaceflight_tracker._get", return_value={"results": expeditions}) as mock_get:
            get_iss_crew()
        assert mock_get.call_count == 1 + spaceflight_tracker._MAX_EXPEDITIONS

    def test_an_expedition_id_that_is_not_a_number_is_not_requested(self):
        with (
            _no_cache(),
            patch(
                "space.spaceflight_tracker._get", return_value={"results": [{"id": "../launch", "name": "Odd"}]}
            ) as mock_get,
        ):
            get_iss_crew()
        assert mock_get.call_count == 1


# ---------------------------------------------------------------------------
# prune_image_cache - OSError on remove
# ---------------------------------------------------------------------------


class TestPruneImageCacheOsError:
    def test_oserror_on_remove_logged_not_raised(self, tmp_path):
        img_dir = tmp_path / "images"
        img_dir.mkdir()
        (img_dir / "orphan.jpg").write_bytes(b"x")
        _age_file(img_dir / "orphan.jpg")  # past the grace window so it is eligible for removal

        with patch("space.spaceflight_tracker._SPACEFLIGHT_IMAGES_DIR", str(img_dir)):
            with patch("os.remove", side_effect=OSError("locked")):
                # Should not raise
                prune_image_cache([])
        assert (img_dir / "orphan.jpg").exists()  # removal failed, file is still there

    def test_non_matching_paths_skipped_in_in_use_build(self, tmp_path):
        """active_data paths not starting with /api/spaceflight/img/ → skipped."""
        img_dir = tmp_path / "images"
        img_dir.mkdir()
        (img_dir / "active.jpg").write_bytes(b"x")
        _age_file(img_dir / "active.jpg")  # past the grace window

        with patch("space.spaceflight_tracker._SPACEFLIGHT_IMAGES_DIR", str(img_dir)):
            prune_image_cache(
                [
                    None,
                    42,
                    "/other/path/active.jpg",
                ]
            )
        assert (img_dir / "active.jpg").exists() is False


# ---------------------------------------------------------------------------
# spaceflight_cache_images_intact - tuple branch
# ---------------------------------------------------------------------------


class TestSpaceflightCacheImagesIntactNonContainerObj:
    def test_integer_value_returns_true(self):
        """obj that is not str/dict/list/tuple hits the implicit-else branch → True."""
        data = {"count": 42}
        assert spaceflight_cache_images_intact(data) is True

    def test_none_value_returns_true(self):
        data = {"status": None}
        assert spaceflight_cache_images_intact(data) is True

    def test_float_value_returns_true(self):
        data = {"probability": 0.95}
        assert spaceflight_cache_images_intact(data) is True


# ---------------------------------------------------------------------------
# _load_backoff_state / _save_backoff_state
# ---------------------------------------------------------------------------


class TestLoadBackoffState:
    def test_returns_empty_when_file_missing(self, tmp_path):
        missing = str(tmp_path / "no_backoff.json")
        with patch("space.spaceflight_tracker._SPACEFLIGHT_BACKOFF_FILE", missing):
            result = spaceflight_tracker._load_backoff_state()
        assert result == {}

    def test_loads_valid_future_entries(self, tmp_path, monkeypatch):
        import time as _time

        future = _time.time() + 3600
        f = tmp_path / "backoff.json"
        f.write_text(json.dumps({"/launch/": future}))
        monkeypatch.setattr(spaceflight_tracker, "_SPACEFLIGHT_BACKOFF_FILE", str(f))
        result = spaceflight_tracker._load_backoff_state()
        assert "/launch/" in result
        assert result["/launch/"] == future

    def test_skips_expired_entries(self, tmp_path, monkeypatch):
        import time as _time

        past = _time.time() - 100
        f = tmp_path / "backoff.json"
        f.write_text(json.dumps({"/old/": past}))
        monkeypatch.setattr(spaceflight_tracker, "_SPACEFLIGHT_BACKOFF_FILE", str(f))
        result = spaceflight_tracker._load_backoff_state()
        assert "/old/" not in result

    def test_skips_invalid_exp_value(self, tmp_path, monkeypatch):

        f = tmp_path / "backoff.json"
        f.write_text(json.dumps({"/bad/": "not-a-number"}))
        monkeypatch.setattr(spaceflight_tracker, "_SPACEFLIGHT_BACKOFF_FILE", str(f))
        result = spaceflight_tracker._load_backoff_state()
        assert "/bad/" not in result

    def test_returns_empty_on_read_error(self, tmp_path, monkeypatch):
        f = tmp_path / "backoff.json"
        f.write_text("not valid json {{{{")
        monkeypatch.setattr(spaceflight_tracker, "_SPACEFLIGHT_BACKOFF_FILE", str(f))
        result = spaceflight_tracker._load_backoff_state()
        assert result == {}


class TestSaveBackoffState:
    def test_writes_active_entries(self, tmp_path, monkeypatch):
        import time as _time

        f = tmp_path / "backoff.json"
        monkeypatch.setattr(spaceflight_tracker, "_SPACEFLIGHT_BACKOFF_FILE", str(f))
        monkeypatch.setattr(spaceflight_tracker, "DATA_DIR_CACHE", str(tmp_path))
        future = _time.time() + 3600
        spaceflight_tracker._backoff_until["/save-test/"] = future
        try:
            spaceflight_tracker._save_backoff_state()
            data = json.loads(f.read_text())
            assert "/save-test/" in data
        finally:
            spaceflight_tracker._backoff_until.pop("/save-test/", None)

    def test_omits_expired_entries(self, tmp_path, monkeypatch):
        import time as _time

        f = tmp_path / "backoff.json"
        monkeypatch.setattr(spaceflight_tracker, "_SPACEFLIGHT_BACKOFF_FILE", str(f))
        monkeypatch.setattr(spaceflight_tracker, "DATA_DIR_CACHE", str(tmp_path))
        spaceflight_tracker._backoff_until["/expired/"] = _time.time() - 1
        try:
            spaceflight_tracker._save_backoff_state()
            data = json.loads(f.read_text())
            assert "/expired/" not in data
        finally:
            spaceflight_tracker._backoff_until.pop("/expired/", None)

    def test_handles_write_error_gracefully(self, monkeypatch):
        with patch("space.spaceflight_tracker.os.makedirs", side_effect=OSError("disk full")):
            spaceflight_tracker._save_backoff_state()  # must not raise


class TestSpaceflightCacheImagesIntactTuple:
    def test_tuple_values_checked(self, tmp_path):
        img_dir = tmp_path / "images"
        img_dir.mkdir()
        (img_dir / "abc.jpg").write_bytes(b"data")

        with patch("space.spaceflight_tracker._SPACEFLIGHT_IMAGES_DIR", str(img_dir)):
            # tuple of image paths
            data = ("/api/spaceflight/img/abc.jpg",)
            result = spaceflight_cache_images_intact(data)
        assert result is True

    def test_tuple_with_missing_image(self, tmp_path):
        img_dir = tmp_path / "images"
        img_dir.mkdir()

        with patch("space.spaceflight_tracker._SPACEFLIGHT_IMAGES_DIR", str(img_dir)):
            data = ("/api/spaceflight/img/missing.jpg",)
            result = spaceflight_cache_images_intact(data)
        assert result is False


# ---------------------------------------------------------------------------
# Merged from former test_coverage_paths3.py
# ---------------------------------------------------------------------------


class TestSpaceflightTrackerBackoffHelpers:
    """Cover _load_backoff_state and _save_backoff_state edge cases."""

    def test_load_backoff_file_not_exists_returns_empty(self, tmp_path, monkeypatch):
        """_load_backoff_state returns {} when the backoff file does not exist."""
        nonexistent = str(tmp_path / "no_backoff.json")
        monkeypatch.setattr(spaceflight_tracker, "_SPACEFLIGHT_BACKOFF_FILE", nonexistent)

        result = spaceflight_tracker._load_backoff_state()
        assert result == {}

    def test_load_backoff_invalid_float_entry_skipped(self, tmp_path, monkeypatch):
        """float(exp) raises TypeError/ValueError → continue."""
        backoff_file = tmp_path / "backoff.json"
        future_ts = time.time() + 3600
        # One valid entry, one with non-numeric value
        backoff_file.write_text(json.dumps({"/valid/": future_ts, "/bad/": "not-a-float"}), encoding="utf-8")
        monkeypatch.setattr(spaceflight_tracker, "_SPACEFLIGHT_BACKOFF_FILE", str(backoff_file))

        result = spaceflight_tracker._load_backoff_state()
        assert "/valid/" in result
        assert "/bad/" not in result

    def test_load_backoff_json_parse_exception(self, tmp_path, monkeypatch):
        """outer exception (JSON parse error) → return {}."""
        backoff_file = tmp_path / "bad_backoff.json"
        backoff_file.write_text("{not valid json", encoding="utf-8")
        monkeypatch.setattr(spaceflight_tracker, "_SPACEFLIGHT_BACKOFF_FILE", str(backoff_file))

        result = spaceflight_tracker._load_backoff_state()
        assert result == {}

    def test_save_backoff_state_write_exception(self, tmp_path, monkeypatch):
        """exception in _save_backoff_state → logged, no raise."""
        monkeypatch.setattr(spaceflight_tracker, "_SPACEFLIGHT_BACKOFF_FILE", str(tmp_path / "x.json"))
        monkeypatch.setattr(
            spaceflight_tracker,
            "_backoff_until",
            {"/test/": time.time() + 3600},
        )

        with patch("space.spaceflight_tracker.os.makedirs", side_effect=OSError("no space")):
            spaceflight_tracker._save_backoff_state()  # must not raise

    def test_load_backoff_expired_entry_excluded(self, tmp_path, monkeypatch):
        """exp_val <= now_ts (expired entry) → if is False → loop continues."""
        backoff_file = tmp_path / "backoff_expired.json"
        expired_ts = time.time() - 3600  # 1 hour in the past → expired
        backoff_file.write_text(json.dumps({"/expired/": expired_ts}), encoding="utf-8")
        monkeypatch.setattr(spaceflight_tracker, "_SPACEFLIGHT_BACKOFF_FILE", str(backoff_file))

        result = spaceflight_tracker._load_backoff_state()
        assert "/expired/" not in result  # expired → not included in returned state
