"""Whose X-Forwarded-* headers are believed (utils/proxy_headers.py).

The middleware is only wired in app.py when *Trust proxy headers* is on, so these tests wrap an
application themselves.
"""

import sys
import types

import pytest

if 'psutil' not in sys.modules:
    sys.modules['psutil'] = types.ModuleType('psutil')

from utils import ingress, proxy_headers
from utils.proxy_headers import ProxyHeadersMiddleware, forwarding_peer, normalize_proxy_addresses

PROXY = '192.168.1.10'
VISITOR = '203.0.113.7'
FORWARDED = {
    'HTTP_X_FORWARDED_FOR': VISITOR,
    'HTTP_X_FORWARDED_PROTO': 'https',
    'HTTP_X_FORWARDED_HOST': 'astro.example.org',
    'HTTP_X_FORWARDED_PORT': '443',
    'HTTP_X_FORWARDED_PREFIX': '/astro',
}


def _environ(peer, **headers):
    return {
        'REMOTE_ADDR': peer,
        'HTTP_HOST': 'board.lan:5000',
        'SERVER_NAME': 'board.lan',
        'SERVER_PORT': '5000',
        'SCRIPT_NAME': '',
        'PATH_INFO': '/api/x',
        'REQUEST_METHOD': 'GET',
        'wsgi.url_scheme': 'http',
        **headers,
    }


def _seen_by_the_app(addresses, peer, headers=FORWARDED):
    """What the application receives of a request sent by *peer*."""
    seen = {}

    def inner(environ, start_response):
        seen.update(environ)
        return [b'']

    ProxyHeadersMiddleware(inner, addresses)(_environ(peer, **headers), lambda *_args: None)
    return seen


def _summary(environ):
    return tuple(environ[key] for key in ('REMOTE_ADDR', 'wsgi.url_scheme', 'HTTP_HOST', 'SCRIPT_NAME'))


BELIEVED = (VISITOR, 'https', 'astro.example.org:443', '/astro')


@pytest.mark.parametrize(
    'addresses, peer',
    [
        ([], '198.51.100.4'),
        ([PROXY], PROXY),
        (['172.18.0.0/16'], '172.18.0.2'),
        (['172.18.0.0/16'], '::ffff:172.18.0.2'),
        (['10.0.0.1', PROXY], PROXY),
        (['fd00::/8'], 'fd00::2'),
    ],
    ids=['no address given', 'the proxy', 'its network', 'IPv4 on a dual-stack socket', 'second of the list', 'IPv6'],
)
def test_the_headers_of_the_proxy_are_applied(addresses, peer):
    """Address of the visitor, scheme, host, port and sub-path all come from the proxy."""
    assert _summary(_seen_by_the_app(addresses, peer)) == BELIEVED


@pytest.mark.parametrize(
    'addresses, peer',
    [
        ([PROXY], '192.168.1.11'),
        ([PROXY], '::ffff:192.168.1.11'),
        ([PROXY], '127.0.0.1'),
        ([PROXY], ''),
        (['172.18.0.0/16'], 'fd00::2'),
    ],
)
def test_the_headers_of_anybody_else_change_nothing(addresses, peer):
    """The request keeps the address it came from: a visitor cannot choose another one."""
    assert _summary(_seen_by_the_app(addresses, peer)) == (peer, 'http', 'board.lan:5000', '')


@pytest.mark.parametrize('stored', [None, 'nonsense', PROXY, ['nonsense'], [None], {}, 5])
def test_a_stored_value_that_cannot_be_read_believes_nobody(stored):
    """Only an empty list means any address."""
    assert _summary(_seen_by_the_app(stored, PROXY))[0] == PROXY


def test_one_unreadable_entry_does_not_stop_the_others():
    assert _summary(_seen_by_the_app(['nonsense', PROXY], PROXY)) == BELIEVED


def test_only_the_last_hop_is_taken_for_the_visitor():
    """What precedes it was sent by the visitor."""
    headers = {'HTTP_X_FORWARDED_FOR': f'192.168.1.50, {VISITOR}'}
    assert _seen_by_the_app([PROXY], PROXY, headers)['REMOTE_ADDR'] == VISITOR


def test_a_forged_address_is_not_a_trusted_network(monkeypatch):
    """A visitor who reaches the port directly gets none of what the home network is given."""
    from app import app

    settings = {'trusted_networks': ['192.168.1.0/24'], 'two_factor_enabled': True}
    monkeypatch.setattr(ingress.security_settings, 'get_security_settings', lambda: settings)
    answers = []

    def inner(environ, start_response):
        with app.request_context(environ):
            answers.append(ingress.from_trusted_network())
        return [b'']

    middleware = ProxyHeadersMiddleware(inner, ['172.18.0.5'])
    for peer in ('203.0.113.66', '172.18.0.5'):
        environ = _environ(peer, HTTP_X_FORWARDED_FOR='192.168.1.50', **{'wsgi.input': None})
        middleware(environ, lambda *_args: None)

    assert answers == [False, True]


def test_a_proxy_missing_from_the_list_is_named_once_in_the_log(monkeypatch):
    """It would otherwise write one line for each request of each visitor."""
    lines = []
    monkeypatch.setattr(proxy_headers.logger, 'warning', lines.append)
    clock = [1000.0]
    monkeypatch.setattr(proxy_headers.time, 'monotonic', lambda: clock[0])
    middleware = ProxyHeadersMiddleware(lambda _environ, _start: [b''], [PROXY])

    def send(peer, **headers):
        middleware(_environ(peer, **headers), lambda *_args: None)

    send('192.168.1.99')  # a direct visitor: nothing to report
    send(PROXY, **FORWARDED)
    assert lines == []

    send('::ffff:172.18.0.9', **FORWARDED)
    send('172.18.0.9', **FORWARDED)
    assert len(lines) == 1
    assert 'sent by 172.18.0.9:' in lines[0]
    assert VISITOR not in lines[0]

    clock[0] += 601
    send('172.18.0.9', **FORWARDED)
    assert len(lines) == 2


@pytest.mark.parametrize(
    'submitted, stored',
    [
        ([], []),
        ([' 192.168.1.10 '], ['192.168.1.10']),
        (['172.18.0.1/16'], ['172.18.0.0/16']),
        (['::ffff:172.18.0.2', '172.18.0.2'], ['172.18.0.2']),
        (['FD00::0002', '2001:db8::/32'], ['fd00::2', '2001:db8::/32']),
    ],
)
def test_addresses_are_stored_in_one_form(submitted, stored):
    assert normalize_proxy_addresses(submitted) == stored


@pytest.mark.parametrize(
    'submitted',
    [
        None,
        PROXY,
        {},
        [''],
        ['proxy.lan'],
        [PROXY, '192.168.1.300'],
        ['192.168.1.0/33'],
        [5],
        [None],
        ['10.0.0.1'] * 21,
    ],
)
def test_anything_else_than_addresses_is_refused(submitted):
    """One wrong entry refuses the list: it is not saved without it."""
    assert normalize_proxy_addresses(submitted) is None


def test_the_proxy_of_a_request_is_the_one_that_connected():
    """The settings page names it; the headers have no say in it."""
    assert forwarding_peer(_seen_by_the_app([], '::ffff:172.18.0.2')) == '172.18.0.2'
    assert forwarding_peer(_seen_by_the_app([PROXY], '172.18.0.2')) == '172.18.0.2'
    assert forwarding_peer(_environ('172.18.0.2', **FORWARDED)) == '172.18.0.2'  # trust is off: no middleware


def test_a_direct_request_has_no_proxy():
    assert forwarding_peer(_seen_by_the_app([], '192.168.1.50', headers={})) is None
    assert forwarding_peer(_environ('not an address', **FORWARDED)) is None


def test_the_home_assistant_panel_has_no_proxy_to_name():
    """Its own middleware reads the headers and removes them."""
    seen = {}
    inner = ProxyHeadersMiddleware(lambda environ, _start: seen.update(environ) or [b''], [])
    environ = _environ(ingress.SUPERVISOR_IP, HTTP_X_INGRESS_PATH='/api/hassio_ingress/token', **FORWARDED)
    ingress.IngressMiddleware(inner)(environ, lambda *_args: None)
    assert seen['REMOTE_ADDR'] == VISITOR
    assert forwarding_peer(seen) is None
