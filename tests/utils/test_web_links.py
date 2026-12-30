"""Tests for utils/web_links.py: an address received from elsewhere is a link only if it leads to the web."""

import pytest

from utils.web_links import web_link


@pytest.mark.parametrize('address', ['https://example.org/a?b=c#d', 'http://example.org', 'HTTPS://Example.org/x'])
def test_a_web_address_is_kept(address):
    assert web_link(address) == address


def test_spaces_around_an_address_are_removed():
    assert web_link('  https://example.org \n') == 'https://example.org'


@pytest.mark.parametrize(
    'value',
    [
        'javascript:alert(1)',
        'JavaScript:alert(1)//https://example.org',
        'java\nscript:alert(1)',
        'data:text/html,hello',
        'file:///etc/hosts',
        'intent://example.org',
        '//example.org',
        '/api/logs',
        'https:example.org',
        '',
        None,
        42,
        ['https://example.org'],
    ],
)
def test_anything_else_is_not_a_link(value):
    assert web_link(value) is None
