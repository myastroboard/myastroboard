"""
Weather utility functions for Open-Meteo API
Provides the Open-Meteo client and its centralized creation to avoid code duplication
"""

import os
from collections.abc import Mapping
from contextlib import suppress
from typing import Any

import requests_cache
from openmeteo_sdk.WeatherApiResponse import WeatherApiResponse

from utils import outbound
from utils.constants import DATA_DIR_CACHE, OPENMETEO_BACKOFF_FACTOR, OPENMETEO_RETRY_COUNT, WEATHER_CACHE_TTL

# Ensure cache directory exists
os.makedirs(DATA_DIR_CACHE, exist_ok=True)

# Open-Meteo answers in a second or two. The calls run in the background jobs, one at a time.
_REQUEST_TIMEOUT = (5, 15)
_EXCHANGE_SECONDS = 45  # with the retries
_RETRY_PAUSES = tuple(OPENMETEO_BACKOFF_FACTOR * 2**attempt for attempt in range(OPENMETEO_RETRY_COUNT))


class _Session(outbound.LibrarySession):
    """The session of an Open-Meteo client: limited in time and size, with a few retries."""

    def __init__(self) -> None:
        super().__init__(
            seconds=_EXCHANGE_SECONDS,
            max_bytes=outbound.DEFAULT_MAX_BYTES,
            timeout=_REQUEST_TIMEOUT,
            pauses=_RETRY_PAUSES,
        )


# requests_cache accepts wider argument types than requests in get(), post()...
class _CachedSession(requests_cache.CacheMixin, _Session):  # pyright: ignore[reportIncompatibleMethodOverride]
    """The same, which keeps the answers for a while."""


class OpenMeteoError(Exception):
    """A request to Open-Meteo that gave no forecast."""


class OpenMeteoClient:
    """Asks Open-Meteo for forecasts in its binary format, which the ``openmeteo_sdk`` classes read.

    The official client is not used: it brings niquests, which replaces urllib3 for the whole application.
    """

    def __init__(self, session: _Session) -> None:
        self._session = session

    def weather_api(self, url: str, params: Mapping[str, Any]) -> list[WeatherApiResponse]:
        """The forecasts of the places in *params*, in the same order; ``OpenMeteoError`` whatever fails."""
        try:
            response = self._session.get(url, params={**params, 'format': 'flatbuffers'})
            if response.status_code in _EXPLAINED_STATUSES:
                with suppress(ValueError):  # not JSON: raise_for_status() gives the status
                    raise OpenMeteoError(response.json())
            response.raise_for_status()
            return _read_forecasts(response.content)
        except Exception as exc:
            raise OpenMeteoError(f'failed to request {url!r}: {exc}') from exc


# A wrong parameter and too many requests: the answer is JSON, with the reason
_EXPLAINED_STATUSES = (400, 429)

# Each forecast comes after its size, a little-endian integer of this many bytes
_SIZE_BYTES = 4
# In place of a size: Open-Meteo failed while it was answering, and the rest is its message ("Unexpected...")
_FAILED_WHILE_ANSWERING = b'Unex'


def _read_forecasts(data: bytes) -> list[WeatherApiResponse]:
    """The forecasts of a binary answer."""
    forecasts: list[WeatherApiResponse] = []
    position = 0
    while position < len(data):
        prefix = data[position : position + _SIZE_BYTES]
        if prefix == _FAILED_WHILE_ANSWERING:
            raise OpenMeteoError(data[position:].decode('utf-8', 'replace'))
        start = position + _SIZE_BYTES
        position = start + int.from_bytes(prefix, 'little')
        if position > len(data):
            raise OpenMeteoError('the answer is incomplete')
        forecasts.append(WeatherApiResponse.GetRootAs(data, start))
    return forecasts


def create_weather_client() -> OpenMeteoClient:
    """
    Create a configured Open-Meteo API client with caching and retry logic
    Used for UI forecasts where caching is beneficial.

    Returns:
        OpenMeteoClient: Configured client instance with:
            - Cache session (1 hour TTL)
            - Retry logic (2 retries with exponential backoff)
    """
    return OpenMeteoClient(
        _CachedSession(os.path.join(DATA_DIR_CACHE, ".weather_cache"), expire_after=WEATHER_CACHE_TTL)
    )


def create_fresh_weather_client() -> OpenMeteoClient:
    """
    Create a non-cached Open-Meteo API client for real-time data.
    Used for SkyTonight conditions where fresh data is required.

    Returns:
        OpenMeteoClient: Configured client instance with:
            - NO caching (always fresh data)
            - Retry logic (2 retries with exponential backoff)
    """
    return OpenMeteoClient(_Session())
