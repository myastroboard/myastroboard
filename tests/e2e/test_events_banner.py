"""Browser end-to-end tests of the events banner (events_alerts.js) and the cards other lists add to it."""

import pytest

pytestmark = pytest.mark.e2e

SUPERNOVA = {
    'id': 1,
    'name': 'SN 2026abcd',
    'kind': 'supernova',
    'galaxy': 'NGC 4414',
    'magnitude': 12.7,
    'discovered': '2026-12-24T03:00:00Z',
    'observable': True,
    'max_altitude': 71,
    'best_time': '2027-01-02T04:10:00Z',
    'hours': 6.4,
}


def test_a_supernova_says_when_it_was_found(logged_in_page):
    """Like any other event, its card has a date line: the day it was found, and that it is up tonight."""
    lines = logged_in_page.evaluate(
        """item => [...createEventAlertCard(transientBannerEvent({ ...item, timezone: 'Europe/Paris' }))
            .querySelector('.event-banner__content').children].map(line => line.textContent.trim())""",
        SUPERNOVA,
    )
    title, description, timing, tonight = lines
    assert 'SN 2026abcd' in title
    assert 'NGC 4414' in description and '12.7' in description and 'December' not in description
    assert timing == 'Found on December 24 \u00b7 Observable tonight'
    assert '71' in tonight and '6.4' in tonight
