"""
Unit tests for weather utilities (weather_utils.py)
"""

import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace

import openmeteo_requests
import pytest

from utils import outbound
from utils.constants import WEATHER_CACHE_TTL
from weather import weather_utils
from weather.weather_openmeteo import _is_openmeteo_transient_error

CLIENTS = [weather_utils.create_weather_client, weather_utils.create_fresh_weather_client]


@pytest.fixture(autouse=True)
def cache_directory(tmp_path, monkeypatch):
    """The stored answers of a test are its own."""
    monkeypatch.setattr(weather_utils, 'DATA_DIR_CACHE', str(tmp_path))
    monkeypatch.setattr(weather_utils, '_RETRY_PAUSES', (0.01, 0.01))
    return tmp_path


@pytest.fixture
def service():
    """A local weather service: ``answers`` is what it sends, one after the other (the last one stays)."""
    state = SimpleNamespace(answers=[(200, b'')], paths=[], drip=False)

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            state.paths.append(self.path)
            status, body = state.answers.pop(0) if len(state.answers) > 1 else state.answers[0]
            self.send_response(status)
            self.send_header('Content-Length', str(10**6 if state.drip else len(body)))
            self.end_headers()
            try:
                self.wfile.write(body)
                while state.drip:
                    time.sleep(0.02)
                    self.wfile.write(b'x')
            except OSError:
                pass  # the client left

        def log_message(self, format, *args):
            pass

    server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True).start()
    state.url = f'http://127.0.0.1:{server.server_port}/v1/forecast'
    yield state
    state.drip = False
    server.shutdown()
    server.server_close()


class TestWeatherClientCreation:
    """What the two clients have in common"""

    @pytest.mark.parametrize('create', CLIENTS)
    def test_returns_an_open_meteo_client(self, create):
        """The session it is given limits every exchange"""
        client = create()
        assert isinstance(client, openmeteo_requests.Client)
        assert isinstance(client._session, outbound.LibrarySession)

    @pytest.mark.parametrize('create', CLIENTS)
    def test_request_is_sent_again_after_a_server_error(self, service, create):
        """Two more attempts, then the answer is used as usual"""
        service.answers = [(500, b''), (502, b''), (200, b'')]
        assert create().weather_api(service.url, params={'latitude': 1}) == []
        assert len(service.paths) == 3

    @pytest.mark.parametrize('create', CLIENTS)
    @pytest.mark.parametrize('status', [500, 502, 503, 504])
    def test_service_that_stays_down(self, service, create, status):
        """The error is one the callers know as temporary"""
        service.answers = [(status, b'')]
        with pytest.raises(openmeteo_requests.OpenMeteoRequestsError) as failed:
            create().weather_api(service.url, params={'latitude': 1})
        assert _is_openmeteo_transient_error(failed.value)
        assert len(service.paths) == 3

    @pytest.mark.parametrize('create', CLIENTS)
    def test_answer_that_never_ends(self, service, create, monkeypatch):
        """The background jobs run one after the other: one of them must not wait for ever"""
        monkeypatch.setattr(weather_utils, '_EXCHANGE_SECONDS', 0.3)
        service.drip = True
        started = time.monotonic()
        with pytest.raises(openmeteo_requests.OpenMeteoRequestsError) as failed:
            create().weather_api(service.url, params={'latitude': 1})
        assert time.monotonic() - started < 3
        assert _is_openmeteo_transient_error(failed.value)


class TestAnswerCache:
    """What sets the two clients apart"""

    def test_same_request_uses_the_stored_answer(self, service, cache_directory):
        """Also from another client: the answers are stored in the cache directory"""
        for _call in range(2):
            weather_utils.create_weather_client().weather_api(service.url, params={'latitude': 1})
        assert len(service.paths) == 1
        weather_utils.create_weather_client().weather_api(service.url, params={'latitude': 2})
        assert len(service.paths) == 2
        assert [path.name for path in cache_directory.glob('.weather_cache*')] == ['.weather_cache.sqlite']

    def test_stored_answers_expire(self):
        """After the same time as the weather cache"""
        assert weather_utils.create_weather_client()._session.settings.expire_after == WEATHER_CACHE_TTL

    def test_fresh_client_always_asks(self, service, cache_directory):
        """Nothing is stored either"""
        client = weather_utils.create_fresh_weather_client()
        for _call in range(2):
            client.weather_api(service.url, params={'latitude': 1})
        assert len(service.paths) == 2
        assert list(cache_directory.iterdir()) == []
