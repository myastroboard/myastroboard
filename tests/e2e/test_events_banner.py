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


SHORT_EVENT = {'title': 'Short', 'importance': 'low'}
LONG_EVENT = {
    'title': 'Long',
    'importance': 'critical',
    'description': 'A description long enough to wrap on a second line of the card. ' * 4,
    'timing_text': 'Tonight',
    'viewing_lines': ['First line to read', 'Second line to read'],
}


@pytest.mark.parametrize('width', [1280, 390])
def test_the_banner_keeps_its_height_from_one_event_to_the_next(logged_in_page, width):
    """Whatever each event has to say, the page below the banner stays where it is, and one card shows at a time."""
    page = logged_in_page
    page.set_viewport_size({'width': width, 'height': 800})
    turns = page.evaluate(
        """events => {
            stopEventsRotary();
            const container = document.getElementById('events-alerts-container');
            container.style.display = 'block';
            startEventsRotary(container, events);
            return [...container.querySelectorAll('.event-banner-dot-hit')].map(dot => {
                dot.click();
                const shown = [...container.querySelectorAll('.event-banner')]
                    .filter(card => getComputedStyle(card).visibility === 'visible');
                return {
                    height: container.offsetHeight,
                    titles: shown.map(card => card.querySelector('.event-banner__title').textContent),
                };
            });
        }""",
        [SHORT_EVENT, LONG_EVENT, SHORT_EVENT],
    )
    assert [turn['titles'] for turn in turns] == [['Short'], ['Long'], ['Short']]
    assert len({turn['height'] for turn in turns}) == 1, turns
