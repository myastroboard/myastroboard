"""
Weather utility functions for Open-Meteo API
Provides centralized weather client creation to avoid code duplication
"""

import os

import openmeteo_requests
import requests_cache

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


def create_weather_client():
    """
    Create a configured Open-Meteo API client with caching and retry logic
    Used for UI forecasts where caching is beneficial.

    Returns:
        openmeteo_requests.Client: Configured client instance with:
            - Cache session (1 hour TTL)
            - Retry logic (2 retries with exponential backoff)
    """
    session = _CachedSession(os.path.join(DATA_DIR_CACHE, ".weather_cache"), expire_after=WEATHER_CACHE_TTL)
    # openmeteo_requests annotates a niquests Session but only calls get() / post() on it, which the requests (-cache)
    # session provides
    client = openmeteo_requests.Client(session=session)  # pyright: ignore[reportArgumentType]
    return client


def create_fresh_weather_client():
    """
    Create a non-cached Open-Meteo API client for real-time data.
    Used for SkyTonight conditions where fresh data is required.

    Returns:
        openmeteo_requests.Client: Configured client instance with:
            - NO caching (always fresh data)
            - Retry logic (2 retries with exponential backoff)
    """
    session = _Session()
    # openmeteo_requests annotates a niquests Session but only calls get() / post() on it, which the requests (-cache)
    # session provides
    client = openmeteo_requests.Client(session=session)  # pyright: ignore[reportArgumentType]
    return client
