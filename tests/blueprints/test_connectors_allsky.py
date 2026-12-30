"""Tests for the AllSky connector endpoints (blueprints/connectors_allsky.py).

Covers every branch of all four routes:
  GET /api/connectors/allsky/status
  GET /api/connectors/allsky/health
  GET /api/connectors/allsky/urls
  GET /api/connectors/allsky/proxy
"""

import sys
import time
import types
from datetime import UTC, datetime, timedelta
from unittest.mock import MagicMock, patch

import pytest
import requests as _requests

if 'psutil' not in sys.modules:
    sys.modules['psutil'] = types.ModuleType('psutil')

from blueprints import connectors_allsky as allsky_routes
from cache import cache_store
from tests.http_answers import HttpAnswer, answering
from tests.session_helpers import fill_session
from utils.auth import user_manager

# ---------------------------------------------------------------------------
# Config helpers
# ---------------------------------------------------------------------------

_CFG_ALLSKY_ENABLED = {
    "url": "http://allsky.local",
    "enabled": True,
    "mqtt_topic": "allsky",
    "modules": {
        "live_image": {"enabled": True},
        "sensor_data": {"enabled": True},
    },
}

_CFG_ALLSKY_URL_ONLY = {
    "url": "http://allsky.local",
    "enabled": False,
    "modules": {},
}

_CFG_ALLSKY_NO_SENSOR = {
    "url": "http://allsky.local",
    "enabled": True,
    "modules": {
        "sensor_data": {"enabled": False},
    },
}


def _config(allsky_cfg=None):
    return {"connectors": {"allsky": allsky_cfg} if allsky_cfg else {}}


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def _clear_allsky_caches():
    """Reset connector caches before each test."""
    cache_store._allsky_health_cache.update({"timestamp": 0, "data": None})
    yield
    cache_store._allsky_health_cache.update({"timestamp": 0, "data": None})


@pytest.fixture
def mqtt_message(tmp_path, monkeypatch):
    """Plant the last MQTT message the subscriber would have stored for AllSky."""
    from connectors import mqtt_subscriber

    monkeypatch.setattr(mqtt_subscriber, "DATA_DIR_CACHE", str(tmp_path))

    def _plant(payload, topic="allsky", age_seconds=10):
        received = datetime.now(UTC) - timedelta(seconds=age_seconds)
        mqtt_subscriber._write_json(
            mqtt_subscriber.last_message_file("allsky"),
            {"topic": topic, "received_at": received.isoformat(timespec="seconds"), "payload": payload},
        )
        return received.isoformat(timespec="seconds")

    return _plant


# ---------------------------------------------------------------------------
# GET /api/connectors/allsky/status
# ---------------------------------------------------------------------------


class TestAllSkyStatus:
    def test_requires_login(self, client):
        resp = client.get('/api/connectors/allsky/status')
        assert resp.status_code == 401

    def test_404_when_not_configured(self, client_user):
        with patch('blueprints.connectors_allsky.load_config', return_value=_config()):
            resp = client_user.get('/api/connectors/allsky/status')
        assert resp.status_code == 404

    def test_404_when_enabled_false(self, client_user):
        with patch('blueprints.connectors_allsky.load_config', return_value=_config(_CFG_ALLSKY_URL_ONLY)):
            resp = client_user.get('/api/connectors/allsky/status')
        assert resp.status_code == 404

    def test_404_when_sensor_module_disabled(self, client_user):
        with patch('blueprints.connectors_allsky.load_config', return_value=_config(_CFG_ALLSKY_NO_SENSOR)):
            resp = client_user.get('/api/connectors/allsky/status')
        assert resp.status_code == 404

    def test_returns_the_last_mqtt_message(self, client_user, mqtt_message):
        """The route answers with the normalised variables of the last message and its receive time."""
        received = mqtt_message({"AS_TEMPERATURE_C": 12.5, "AS_DAY_OR_NIGHT": "NIGHT", "utc": 1791443507})
        with patch('blueprints.connectors_allsky.load_config', return_value=_config(_CFG_ALLSKY_ENABLED)):
            resp = client_user.get('/api/connectors/allsky/status')
        assert resp.status_code == 200
        body = resp.get_json()
        assert body["AS_TEMPERATURE_C"] == 12.5
        assert body["DAY_OR_NIGHT"] == "NIGHT"
        assert body["_received_at"] == received

    def test_empty_until_a_message_arrives(self, client_user, mqtt_message):
        """No message stored yet: an empty object, which the card shows as "no reading yet"."""
        with patch('blueprints.connectors_allsky.load_config', return_value=_config(_CFG_ALLSKY_ENABLED)):
            resp = client_user.get('/api/connectors/allsky/status')
        assert resp.status_code == 200
        assert resp.get_json() == {}


# ---------------------------------------------------------------------------
# GET /api/connectors/allsky/health
# ---------------------------------------------------------------------------


class TestAllSkyHealth:
    def test_requires_login(self, client):
        resp = client.get('/api/connectors/allsky/health')
        assert resp.status_code == 401

    def test_200_no_url_configured(self, client_user):
        with patch('blueprints.connectors_allsky.load_config', return_value=_config()):
            resp = client_user.get('/api/connectors/allsky/health')
        assert resp.status_code == 200
        data = resp.get_json()
        assert data['reachable'] is False
        assert 'error' in data

    def test_returns_cached_when_fresh(self, client_user):
        health_data = {"reachable": True, "modules": {"live_image": {"ok": True, "detail": "200 OK"}}}
        cache_store._allsky_health_cache["data"] = health_data
        cache_store._allsky_health_cache["timestamp"] = time.time()  # just now

        with patch('blueprints.connectors_allsky.load_config', return_value=_config(_CFG_ALLSKY_ENABLED)):
            resp = client_user.get('/api/connectors/allsky/health')
        assert resp.status_code == 200
        assert resp.get_json() == health_data

    def test_fetches_when_cache_stale(self, client_user):
        fresh_health = {"reachable": True, "modules": {}}
        mock_connector = MagicMock()
        mock_connector.health_check.return_value = fresh_health

        cache_store._allsky_health_cache["data"] = None
        cache_store._allsky_health_cache["timestamp"] = 0  # stale

        with patch('blueprints.connectors_allsky.load_config', return_value=_config(_CFG_ALLSKY_ENABLED)):
            with patch('blueprints.connectors_allsky.AllSkyConnector', return_value=mock_connector):
                resp = client_user.get('/api/connectors/allsky/health')
        assert resp.status_code == 200
        assert resp.get_json() == fresh_health
        assert cache_store._allsky_health_cache["data"] == fresh_health

    def test_fetches_when_cache_older_than_300s(self, client_user):
        stale_data = {"reachable": False, "modules": {}}
        fresh_health = {"reachable": True, "modules": {}}
        mock_connector = MagicMock()
        mock_connector.health_check.return_value = fresh_health

        cache_store._allsky_health_cache["data"] = stale_data
        cache_store._allsky_health_cache["timestamp"] = time.time() - 400  # 400s old → stale

        with patch('blueprints.connectors_allsky.load_config', return_value=_config(_CFG_ALLSKY_ENABLED)):
            with patch('blueprints.connectors_allsky.AllSkyConnector', return_value=mock_connector):
                resp = client_user.get('/api/connectors/allsky/health')
        assert resp.get_json() == fresh_health

    # POST - quick URL probe (test button, no save required)

    def test_post_requires_login(self, client):
        resp = client.post('/api/connectors/allsky/health', json={"url": "http://192.168.1.1"})
        assert resp.status_code == 401

    @pytest.mark.parametrize('role', ['user', 'read-only'])
    def test_post_is_for_administrators(self, client, role):
        """Only the account that can save a connector can make the server contact an address."""
        user = user_manager.create_user(f'allsky-{role}', 'a-long-password', role)
        with client.session_transaction() as session:
            fill_session(session, user)
        with patch('requests.head') as head, patch('requests.get') as get:
            resp = client.post('/api/connectors/allsky/health', json={"url": "http://192.168.1.1"})
        assert resp.status_code == 403
        head.assert_not_called()
        get.assert_not_called()

    @pytest.mark.parametrize('body', [[], ["http://192.168.1.1"], "http://192.168.1.1", 3, {"url": None}])
    def test_post_400_when_the_body_holds_no_url(self, client_admin, body):
        resp = client_admin.post('/api/connectors/allsky/health', json=body)
        assert resp.status_code == 400

    def test_post_probes_the_typed_port_and_follows_no_redirect(self, client_admin):
        """The request goes to the address and port that were checked, and nowhere else."""
        with patch('requests.head', return_value=MagicMock(status_code=302)) as head:
            resp = client_admin.post('/api/connectors/allsky/health', json={"url": "http://192.168.1.1:8080/allsky"})
        assert resp.get_json() == {"reachable": True}
        head.assert_called_once()
        assert head.call_args.args == ('http://192.168.1.1:8080/',)
        assert head.call_args.kwargs['allow_redirects'] is False

    def test_post_400_when_no_url(self, client_admin):
        resp = client_admin.post('/api/connectors/allsky/health', json={})
        assert resp.status_code == 400

    def test_post_reachable_true_on_200(self, client_admin):
        mock_resp = MagicMock(status_code=200)
        with patch('requests.head', return_value=mock_resp):
            resp = client_admin.post('/api/connectors/allsky/health', json={"url": "http://192.168.1.1"})
        assert resp.status_code == 200
        assert resp.get_json()["reachable"] is True

    def test_post_reachable_false_on_connection_error(self, client_admin):
        with patch('requests.head', side_effect=_requests.exceptions.ConnectionError):
            resp = client_admin.post('/api/connectors/allsky/health', json={"url": "http://192.168.1.1"})
        assert resp.status_code == 200
        assert resp.get_json()["reachable"] is False

    def test_post_falls_back_to_get_on_405(self, client_admin):
        head_resp = MagicMock(status_code=405)
        get_resp = MagicMock(status_code=200)
        with patch('requests.head', return_value=head_resp):
            with patch('requests.get', return_value=get_resp):
                resp = client_admin.post('/api/connectors/allsky/health', json={"url": "http://192.168.1.1"})
        assert resp.get_json()["reachable"] is True

    def test_post_400_when_invalid_scheme(self, client_admin):
        resp = client_admin.post('/api/connectors/allsky/health', json={"url": "ftp://192.168.1.1"})
        assert resp.status_code == 400
        assert "http" in resp.get_json()["error"]

    def test_post_400_when_no_hostname(self, client_admin):
        resp = client_admin.post('/api/connectors/allsky/health', json={"url": "http://"})
        assert resp.status_code == 400
        assert "host" in resp.get_json()["error"]

    def test_post_400_when_loopback(self, client_admin):
        resp = client_admin.post('/api/connectors/allsky/health', json={"url": "http://127.0.0.1"})
        assert resp.status_code == 400
        assert "not allowed" in resp.get_json()["error"]

    def test_post_400_when_link_local(self, client_admin):
        resp = client_admin.post('/api/connectors/allsky/health', json={"url": "http://169.254.169.254"})
        assert resp.status_code == 400
        assert "not allowed" in resp.get_json()["error"]

    def test_post_400_when_unresolvable_host(self, client_admin):
        import socket

        with patch('socket.getaddrinfo', side_effect=socket.gaierror):
            resp = client_admin.post('/api/connectors/allsky/health', json={"url": "http://nonexistent.invalid"})
        assert resp.status_code == 400
        assert "resolve" in resp.get_json()["error"]


# ---------------------------------------------------------------------------
# GET /api/connectors/allsky/urls
# ---------------------------------------------------------------------------


class TestAllSkyUrls:
    def test_requires_login(self, client):
        resp = client.get('/api/connectors/allsky/urls')
        assert resp.status_code == 401

    def test_404_when_not_configured(self, client_user):
        with patch('blueprints.connectors_allsky.load_config', return_value=_config()):
            resp = client_user.get('/api/connectors/allsky/urls')
        assert resp.status_code == 404

    def test_404_when_enabled_false(self, client_user):
        with patch('blueprints.connectors_allsky.load_config', return_value=_config(_CFG_ALLSKY_URL_ONLY)):
            resp = client_user.get('/api/connectors/allsky/urls')
        assert resp.status_code == 404

    def test_returns_proxy_urls(self, client_user):
        direct = {"live_image": "http://allsky.local/current/tmp/image.jpg"}
        mock_connector = MagicMock()
        mock_connector.get_module_urls.return_value = direct

        with patch('blueprints.connectors_allsky.load_config', return_value=_config(_CFG_ALLSKY_ENABLED)):
            with patch('blueprints.connectors_allsky.AllSkyConnector', return_value=mock_connector):
                resp = client_user.get('/api/connectors/allsky/urls')
        assert resp.status_code == 200
        data = resp.get_json()
        assert 'live_image' in data
        assert '/api/connectors/allsky/proxy?module=live_image' == data['live_image']

    def test_date_param_forwarded(self, client_user):
        mock_connector = MagicMock()
        mock_connector.get_module_urls.return_value = {}

        with patch('blueprints.connectors_allsky.load_config', return_value=_config(_CFG_ALLSKY_ENABLED)):
            with patch('blueprints.connectors_allsky.AllSkyConnector', return_value=mock_connector):
                resp = client_user.get('/api/connectors/allsky/urls?date=20260101')
        assert resp.status_code == 200
        mock_connector.get_module_urls.assert_called_once_with(date_str='20260101')

    def test_400_when_date_malformed(self, client_user):
        with patch('blueprints.connectors_allsky.load_config', return_value=_config(_CFG_ALLSKY_ENABLED)):
            resp = client_user.get('/api/connectors/allsky/urls?date=not-a-date')
        assert resp.status_code == 400
        assert 'YYYYMMDD' in resp.get_json()['error']

    def test_proxy_url_includes_date_suffix(self, client_user):
        direct = {"keogram": "http://allsky.local/keograms/keogram-20260101.jpg"}
        mock_connector = MagicMock()
        mock_connector.get_module_urls.return_value = direct

        with patch('blueprints.connectors_allsky.load_config', return_value=_config(_CFG_ALLSKY_ENABLED)):
            with patch('blueprints.connectors_allsky.AllSkyConnector', return_value=mock_connector):
                resp = client_user.get('/api/connectors/allsky/urls?date=20260101')
        data = resp.get_json()
        assert data['keogram'] == '/api/connectors/allsky/proxy?module=keogram&date=20260101'


# ---------------------------------------------------------------------------
# GET /api/connectors/allsky/proxy
# ---------------------------------------------------------------------------


class TestAllSkyProxy:
    def test_requires_login(self, client):
        resp = client.get('/api/connectors/allsky/proxy?module=live_image')
        assert resp.status_code == 401

    def test_400_when_no_module_param(self, client_user):
        resp = client_user.get('/api/connectors/allsky/proxy')
        assert resp.status_code == 400

    def test_503_when_not_configured(self, client_user):
        with patch('blueprints.connectors_allsky.load_config', return_value=_config()):
            resp = client_user.get('/api/connectors/allsky/proxy?module=live_image')
        assert resp.status_code == 503

    def test_503_when_enabled_false(self, client_user):
        with patch('blueprints.connectors_allsky.load_config', return_value=_config(_CFG_ALLSKY_URL_ONLY)):
            resp = client_user.get('/api/connectors/allsky/proxy?module=live_image')
        assert resp.status_code == 503

    def test_400_when_date_malformed(self, client_user):
        with patch('blueprints.connectors_allsky.load_config', return_value=_config(_CFG_ALLSKY_ENABLED)):
            resp = client_user.get('/api/connectors/allsky/proxy?module=live_image&date=not-a-date')
        assert resp.status_code == 400
        assert 'YYYYMMDD' in resp.get_json()['error']

    def test_404_when_module_not_found(self, client_user):
        mock_connector = MagicMock()
        mock_connector.get_module_urls.return_value = {}  # module absent

        with patch('blueprints.connectors_allsky.load_config', return_value=_config(_CFG_ALLSKY_ENABLED)):
            with patch('blueprints.connectors_allsky.AllSkyConnector', return_value=mock_connector):
                resp = client_user.get('/api/connectors/allsky/proxy?module=keogram')
        assert resp.status_code == 404

    def test_proxies_content_successfully(self, client_user):
        mock_connector = MagicMock()
        mock_connector.get_module_urls.return_value = {"live_image": "http://allsky.local/current/tmp/image.jpg"}

        upstream = HttpAnswer(b"fake-image-data", headers={"Content-Type": "image/jpeg", "Content-Length": "15"})

        with patch('blueprints.connectors_allsky.load_config', return_value=_config(_CFG_ALLSKY_ENABLED)):
            with patch('blueprints.connectors_allsky.AllSkyConnector', return_value=mock_connector):
                with patch('requests.get', answering(upstream)):
                    resp = client_user.get('/api/connectors/allsky/proxy?module=live_image')
        assert resp.status_code == 200
        assert b"fake-image-data" in resp.data
        resp.close()

    @staticmethod
    def _ask(client, module, status=200, **headers):
        """Ask for ``module`` when the AllSky web server answers with ``status`` and ``headers``."""
        connector = MagicMock()
        connector.get_module_urls.return_value = {module: 'http://allsky.local/file'}
        upstream = HttpAnswer(
            b'from the camera', status, {name.replace('_', '-'): value for name, value in headers.items()}
        )
        with (
            patch('blueprints.connectors_allsky.load_config', return_value=_config(_CFG_ALLSKY_ENABLED)),
            patch('blueprints.connectors_allsky.AllSkyConnector', return_value=connector),
            patch('requests.get', answering(upstream)),
        ):
            response = client.get(f'/api/connectors/allsky/proxy?module={module}')
            body = response.data
            response.close()
        return response, body, upstream

    @pytest.mark.parametrize(
        ('module', 'declared', 'served'),
        [
            ('live_image', 'image/jpeg', 'image/jpeg'),
            ('live_image', 'IMAGE/PNG; charset=binary', 'image/png'),
            ('live_image', 'image/jpg', 'image/jpeg'),
            ('keogram', 'application/octet-stream', 'image/jpeg'),
            ('startrails', '', 'image/jpeg'),
            ('daily_timelapse', 'video/mp4', 'video/mp4'),
            ('daily_timelapse', 'application/octet-stream', 'video/mp4'),
        ],
    )
    def test_a_picture_or_a_video_is_handed_over(self, client_user, module, declared, served):
        """The type is one of the module's own, also when the web server names none."""
        response, body, _ = self._ask(client_user, module, Content_Type=declared)
        assert response.status_code == 200
        assert response.headers['Content-Type'] == served
        assert response.headers['X-Content-Type-Options'] == 'nosniff'
        assert 'sandbox' in response.headers['Content-Security-Policy']
        assert body == b'from the camera'

    @pytest.mark.parametrize(
        ('module', 'declared'),
        [
            ('live_image', 'text/html'),
            ('live_image', 'image/svg+xml'),
            ('keogram', 'application/xhtml+xml; charset=utf-8'),
            ('startrails', 'text/javascript'),
            ('live_image', 'video/mp4'),
            ('daily_timelapse', 'text/html'),
            ('daily_timelapse', 'application/pdf'),
        ],
    )
    def test_any_other_content_is_not_handed_over(self, client_user, module, declared):
        """A sign-in page of the camera, for example: an error, and none of its content."""
        response, body, upstream = self._ask(client_user, module, Content_Type=declared)
        assert response.status_code == 502
        assert response.mimetype == 'application/json'
        assert b'from the camera' not in body
        assert upstream.closed

    @pytest.mark.parametrize(
        ('upstream_status', 'status'), [(404, 404), (416, 416), (401, 502), (403, 502), (500, 502), (204, 502)]
    )
    def test_an_error_of_the_camera_stays_an_error(self, client_user, upstream_status, status):
        """Its error page is not handed over; a refusal by the camera is not one by the app."""
        response, body, upstream = self._ask(client_user, 'keogram', upstream_status, Content_Type='image/jpeg')
        assert response.status_code == status
        assert b'from the camera' not in body
        assert upstream.closed

    @pytest.mark.parametrize(
        ('module', 'declared', 'megabytes'),
        [('live_image', 'image/jpeg', 100), ('keogram', '', 100), ('daily_timelapse', 'video/mp4', 2048)],
    )
    def test_the_transfer_has_limits(self, client_user, monkeypatch, module, declared, megabytes):
        """A size for the type of file, and a time for each piece of it."""
        limits = []

        def pieces(_response, *, seconds, max_bytes):
            limits.append((seconds, max_bytes))
            return iter([b'one piece, ', b'another'])

        monkeypatch.setattr(allsky_routes.outbound, 'pieces', pieces)
        _, body, _ = self._ask(client_user, module, Content_Type=declared)
        assert body == b'one piece, another'
        assert limits == [(30, megabytes * 1024 * 1024)]

    def test_a_compressed_file_is_refused(self, client_user):
        """It is asked for as it is: its size and its ranges are those of the file."""
        response, _, upstream = self._ask(client_user, 'live_image', Content_Type='image/jpeg', Content_Encoding='gzip')
        assert response.status_code == 502
        assert upstream.closed

    def test_only_well_formed_headers_are_handed_over(self, client_user):
        """The size and the range of a video pass; anything unexpected in them does not."""
        response, _, _ = self._ask(
            client_user,
            'daily_timelapse',
            206,
            Content_Type='video/mp4',
            Content_Range='bytes 0-14/500',
            Accept_Ranges='bytes\r\n folded',
            Set_Cookie='a=b',
        )
        assert response.status_code == 206
        assert response.headers['Content-Range'] == 'bytes 0-14/500'
        assert 'Accept-Ranges' not in response.headers
        assert 'a=b' not in str(response.headers)

    def test_504_on_timeout(self, client_user):
        mock_connector = MagicMock()
        mock_connector.get_module_urls.return_value = {"live_image": "http://allsky.local/current/tmp/image.jpg"}

        with patch('blueprints.connectors_allsky.load_config', return_value=_config(_CFG_ALLSKY_ENABLED)):
            with patch('blueprints.connectors_allsky.AllSkyConnector', return_value=mock_connector):
                with patch('requests.get', side_effect=_requests.exceptions.Timeout):
                    resp = client_user.get('/api/connectors/allsky/proxy?module=live_image')
        assert resp.status_code == 504

    def test_502_on_connection_error(self, client_user):
        mock_connector = MagicMock()
        mock_connector.get_module_urls.return_value = {"live_image": "http://allsky.local/current/tmp/image.jpg"}

        with patch('blueprints.connectors_allsky.load_config', return_value=_config(_CFG_ALLSKY_ENABLED)):
            with patch('blueprints.connectors_allsky.AllSkyConnector', return_value=mock_connector):
                with patch('requests.get', side_effect=_requests.exceptions.ConnectionError("refused")):
                    resp = client_user.get('/api/connectors/allsky/proxy?module=live_image')
        assert resp.status_code == 502

    def test_range_header_forwarded(self, client_user):
        mock_connector = MagicMock()
        mock_connector.get_module_urls.return_value = {"live_image": "http://allsky.local/current/tmp/image.jpg"}

        upstream = HttpAnswer(
            b"partial",
            206,
            {"Content-Type": "image/jpeg", "Content-Range": "bytes 0-1023/12345", "Accept-Ranges": "bytes"},
        )

        captured = {}

        def _fake_get(url, headers, hooks, **_options):
            captured['headers'] = headers
            return upstream.deliver(url, hooks)

        with patch('blueprints.connectors_allsky.load_config', return_value=_config(_CFG_ALLSKY_ENABLED)):
            with patch('blueprints.connectors_allsky.AllSkyConnector', return_value=mock_connector):
                with patch('requests.get', side_effect=_fake_get):
                    resp = client_user.get(
                        '/api/connectors/allsky/proxy?module=live_image',
                        headers={"Range": "bytes=0-1023"},
                    )
        assert resp.status_code == 206
        assert captured['headers'].get('Range') == 'bytes=0-1023'
        resp.close()
