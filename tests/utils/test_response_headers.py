"""Tests for utils/response_headers.py: only the pages of the app may behave as pages."""

import mimetypes

import pytest

import app as app_module
from utils import response_headers

_POLICY = 'Content-Security-Policy'
_TYPE_OPTIONS = 'X-Content-Type-Options'


def test_the_listed_pages_exist():
    """A page that is renamed must follow here, or it would lose its scripts and its style."""
    assert response_headers.PAGE_ENDPOINTS <= set(app_module.app.view_functions)


def test_every_route_of_the_api_is_covered():
    """Whatever is added under /api/ holds data or files, never a page."""
    pages = {
        rule.rule for rule in app_module.app.url_map.iter_rules() if rule.endpoint in response_headers.PAGE_ENDPOINTS
    }
    assert not [path for path in pages if path.startswith('/api/')]


@pytest.mark.parametrize('path', ['/api/auth/status', '/api/moon', '/health', '/no-such-address', '/api/no-such-route'])
def test_data_and_errors_cannot_run_anything(client, path):
    """Answers, refusals and error pages alike: no script, and the declared type is final."""
    response = client.get(path)
    assert response.headers[_TYPE_OPTIONS] == 'nosniff'
    policy = response.headers[_POLICY]
    assert "default-src 'none'" in policy
    assert 'sandbox' in policy
    assert 'allow-scripts' not in policy
    response.close()


@pytest.mark.parametrize('path', ['/login', '/offline.html', '/sw.js', '/static/js/app.js'])
def test_the_pages_of_the_app_keep_their_scripts(client, path):
    """The policy is for data: a page, its scripts and the service worker work as before."""
    response = client.get(path)
    assert response.status_code == 200
    assert response.headers[_TYPE_OPTIONS] == 'nosniff'
    assert _POLICY not in response.headers
    response.close()


def test_the_dashboard_keeps_its_scripts(client_user):
    """The page behind the sign-in too."""
    assert _POLICY not in client_user.get('/').headers


def test_a_pdf_opens_in_the_viewer_of_the_browser():
    """Browsers block their PDF viewer under a sandbox; the type stays final."""
    with app_module.app.test_request_context('/api/some/file'):
        response = response_headers.protect(app_module.app.response_class(b'%PDF-', mimetype='application/pdf'))
    assert response.headers[_TYPE_OPTIONS] == 'nosniff'
    assert _POLICY not in response.headers


def test_a_route_cannot_loosen_the_policy_by_accident():
    """A policy already set by a route is replaced by the common one."""
    with app_module.app.test_request_context('/api/some/file'):
        answer = app_module.app.response_class('<p>', mimetype='text/html', headers={_POLICY: "script-src 'self'"})
        response = response_headers.protect(answer)
    assert response.headers.getlist(_POLICY) == [response_headers.DATA_POLICY]


def test_scripts_and_styles_have_the_type_browsers_ask_for():
    """With ``nosniff`` they would not be used under any other type, whatever the computer declares."""
    assert mimetypes.guess_type('app.js')[0] == 'text/javascript'
    assert mimetypes.guess_type('loader.mjs')[0] == 'text/javascript'
    assert mimetypes.guess_type('main.css')[0] == 'text/css'
