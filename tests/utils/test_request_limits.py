"""Tests for utils.request_limits: how large a request body each route accepts."""

import io
import json

import pytest

from utils import request_limits

_PREVIEW = '/api/observation-sessions/import/preview'


def test_every_listed_route_exists():
    """A renamed route must not silently fall back to the small default."""
    from app import app

    assert set(request_limits._ENDPOINT_MAX_BYTES) <= set(app.view_functions)


def test_routes_that_receive_a_file_accept_it():
    """The limit of the request leaves room for the file it carries."""
    from utils.uploads import MAX_UPLOAD_BYTES

    for signed_in in (True, False):
        limit = request_limits.body_limit('astrodex.upload_astrodex_image', signed_in)
        assert limit is not None and limit > MAX_UPLOAD_BYTES
        assert request_limits.body_limit('admin.backup_restore_api', signed_in) is None


def test_the_largest_fits_review_is_accepted():
    """20,000 header records with every value at the FITS limit (68 characters) fit, so no real
    folder is refused."""
    from observation import fits_import

    value = 'x' * 68
    record = {
        key: value for key in ('object', 'date_obs', 'date_loc', 'filter', 'imagetyp', 'telescop', 'instrume', 'eqmode')
    }
    record.update({'exposure': 86400.123456, 'stack_count': 999999, 'total_exposure': 2592000.123456})
    body = json.dumps({'frames': [record] * fits_import.MAX_FRAMES, 'location_name': value, 'timezone': value})
    for endpoint in ('observation_sessions.preview_fits_import', 'observation_sessions.apply_fits_import'):
        limit = request_limits.body_limit(endpoint, True)
        assert limit is not None and len(body.encode('utf-8')) < limit


def test_a_large_body_is_refused_before_sign_in(client):
    """The sign-in route is open to anybody: it takes a small form, and reads nothing larger."""
    response = client.post('/api/auth/login', json={'username': 'x' * request_limits.ANONYMOUS_MAX_BYTES})
    assert response.status_code == 413
    assert response.get_json() == {'error': 'request_too_large', 'max_bytes': request_limits.ANONYMOUS_MAX_BYTES}
    small = client.post('/api/auth/login', json={'username': 'x' * 1000, 'password': 'y'})
    assert small.status_code == 401


def test_a_signed_in_account_has_a_limit_too(client_user):
    """Any account's JSON is bounded, with room for what the app saves."""
    accepted = client_user.post('/api/convert-coordinates', json={'pad': 'x' * (1024 * 1024)})
    assert accepted.status_code == 400  # read, and refused for its content
    refused = client_user.post('/api/convert-coordinates', json={'pad': 'x' * request_limits.DEFAULT_MAX_BYTES})
    assert refused.status_code == 413


def test_the_fits_review_has_a_larger_limit(client_user, monkeypatch):
    """Its limit is its own, and holds as well."""
    frames = {'frames': [{'object': 'M 31', 'filter': 'x' * 60}] * 25_000}
    review = client_user.post(_PREVIEW, json=frames)
    assert review.status_code == 400 and review.get_json()['error'] == 'too_many_files'
    monkeypatch.setitem(request_limits._ENDPOINT_MAX_BYTES, 'observation_sessions.preview_fits_import', 2000)
    assert client_user.post(_PREVIEW, json=frames).status_code == 413


def test_an_expired_session_sending_a_file_is_told_to_sign_in(client):
    """The file is not read, and the answer is about the session, not about the size."""
    data = {'file': (io.BytesIO(b'x' * (request_limits.ANONYMOUS_MAX_BYTES * 2)), 'photo.jpg')}
    assert client.post('/api/astrodex/upload', data=data).status_code == 401


def test_a_body_without_its_length_stops_at_the_limit(client_user, monkeypatch):
    """A body sent in pieces, with no length announced, is not read past the limit."""
    monkeypatch.setattr(request_limits, 'DEFAULT_MAX_BYTES', 1000)
    read = []

    class _Endless(io.RawIOBase):
        def readable(self):
            return True

        def readinto(self, buffer):
            read.append(len(buffer))
            buffer[:] = b' ' * len(buffer)
            return len(buffer)

    response = client_user.post(
        '/api/convert-coordinates',
        headers={'Transfer-Encoding': 'chunked'},
        content_type='application/json',
        environ_overrides={'wsgi.input': _Endless(), 'wsgi.input_terminated': True},
    )
    assert response.status_code >= 400
    assert sum(read) < 200_000


@pytest.mark.parametrize('path', ['/api/health', '/login'])
def test_requests_without_a_body_are_not_concerned(client, path, monkeypatch):
    monkeypatch.setattr(request_limits, 'ANONYMOUS_MAX_BYTES', 0)
    assert client.get(path).status_code == 200
