"""Tests for the log-safe description of failed requests (utils/request_errors.py)."""

import pytest
import requests

from utils.request_errors import describe_request_error

_URL = 'https://api.example.test/v1/forecast?latitude=48.8566&longitude=2.3522'


def _http_error(status: int) -> requests.HTTPError:
    response = requests.Response()
    response.status_code = status
    return requests.HTTPError(f'{status} Server Error for url: {_URL}', response=response)


def test_http_error_gives_its_type_and_status_without_the_url():
    """The status is what a reader of the log needs; the URL carries the observing site."""
    assert describe_request_error(_http_error(503)) == 'HTTPError, HTTP 503'


def test_connection_error_gives_only_its_type():
    """A connection error quotes the whole request path in its text: none of it is repeated."""
    error = requests.ConnectionError(f"Max retries exceeded with url: {_URL} (Caused by '...')")
    assert describe_request_error(error) == 'ConnectionError'


def test_wrapped_error_gives_the_types_and_status_of_its_causes():
    """The status is found on the original error when a caller raised its own on top of it."""
    with pytest.raises(RuntimeError) as raised:
        try:
            raise _http_error(429)
        except requests.HTTPError as error:
            raise RuntimeError(f'failed on {_URL}') from error
    assert describe_request_error(raised.value) == 'RuntimeError <- HTTPError, HTTP 429'


def test_context_is_followed_unless_the_caller_suppressed_it():
    """An error raised while handling another one names both; ``from None`` keeps only the last."""

    def _raise(suppressed: bool):
        try:
            raise requests.Timeout('slow')
        except requests.Timeout:
            if suppressed:
                raise ValueError('bad') from None
            int('bad')  # fails on its own while the first error is being handled

    with pytest.raises(ValueError) as with_context:
        _raise(suppressed=False)
    with pytest.raises(ValueError) as without_context:
        _raise(suppressed=True)
    assert describe_request_error(with_context.value) == 'ValueError <- Timeout'
    assert describe_request_error(without_context.value) == 'ValueError'


def test_a_circular_chain_ends():
    """Two errors naming each other as their cause do not loop for ever."""
    first, second = ValueError('a'), KeyError('b')
    first.__cause__, second.__cause__ = second, first
    assert describe_request_error(first) == 'ValueError <- KeyError'


def test_reason_of_the_api_is_kept_when_it_holds_no_number():
    """Open-Meteo raises with its JSON body: its reason is useful, and safe without any value in it."""
    error = ValueError({'error': True, 'reason': 'Too many concurrent requests'})
    assert describe_request_error(error) == 'ValueError, Too many concurrent requests'


@pytest.mark.parametrize(
    'body',
    [
        {'error': True, 'reason': 'Latitude must be in range. Given: 48.8566.'},
        {'error': True, 'reason': ''},
        {'error': True, 'reason': {'latitude': 48.8566}},
        {'error': True},
        'Latitude must be in range. Given: 48.8566.',
    ],
)
def test_reason_that_could_quote_a_parameter_is_left_out(body):
    """A reason with a number in it, or an unexpected body, gives only the type of the error."""
    assert describe_request_error(ValueError(body)) == 'ValueError'


def test_long_reason_is_cut():
    """A reason stays one short part of a log line."""
    description = describe_request_error(ValueError({'reason': 'x' * 1000}))
    assert description == f'ValueError, {"x" * 120}'
