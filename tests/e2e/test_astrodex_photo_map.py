"""Browser end-to-end tests for the Astrodex Photo Map (static/js/astrodex_map.js).

The map is drawn in the browser by Leaflet and the vendored Leaflet.markercluster plugin, so no
Python test reaches it. These tests pin down what the page relies on from that plugin - the
`L.markerClusterGroup` factory of its global build, cluster bubbles, `clusterclick` with
`getAllChildMarkers()`, and the translated `clusterLabel` - so a vendored update that breaks
any of them fails here instead of on a user's map.

`/api/astrodex/map` is answered by the test itself: geotagged pictures would otherwise need
real uploads with EXIF positions, and only the shape of the payload matters to the map.
"""

import json

import pytest

pytestmark = pytest.mark.e2e

# Four photos around Paris and two around Lyon cluster at the initial zoom; Marseille stays alone.
_POINTS = [
    {'latitude': lat, 'longitude': lon, 'location_name': place, 'item_name': name, 'filename': f'map_test_{index}.jpg'}
    for index, (lat, lon, place, name) in enumerate(
        [
            (48.85, 2.35, 'Paris', 'M31'),
            (48.86, 2.36, 'Paris', 'M42'),
            (48.84, 2.34, 'Paris', 'M45'),
            (48.87, 2.33, 'Paris', 'M51'),
            (45.76, 4.84, 'Lyon', 'M13'),
            (45.77, 4.83, 'Lyon', 'M27'),
            (43.30, 5.37, 'Marseille', 'M57'),
        ]
    )
]

_CLUSTERS = '#astrodex-photo-map .marker-cluster'
_SINGLE_MARKERS = '#astrodex-photo-map .leaflet-marker-icon:not(.marker-cluster)'


@pytest.fixture
def photo_map_page(open_authenticated_page):
    """The Photo Map sub-tab, drawn from the test's own map payload, with page errors collected."""
    errors = []

    def _serve_map(route):
        route.fulfill(
            status=200,
            content_type='application/json',
            body=json.dumps({'points': _POINTS, 'total_without_location': 0}),
        )

    page = open_authenticated_page()
    page.on('pageerror', lambda exc: errors.append(str(exc)))
    page.route('**/api/astrodex/map*', _serve_map)
    page.click('.main-tab-btn[data-tab="astrodex"]')
    page.click('#astrodex-tab .sub-tab-btn[data-subtab="photo-map"]')
    page.wait_for_selector(_CLUSTERS, timeout=30000)
    page.errors = errors
    return page


def test_nearby_photos_are_grouped_into_bubbles_and_an_isolated_one_stays_a_pin(photo_map_page):
    """The plugin's global build loads and groups the photos: one bubble per city, a plain pin for Marseille."""
    page = photo_map_page

    assert page.evaluate("typeof L.markerClusterGroup") == 'function'
    counts = sorted(int(text) for text in page.locator(_CLUSTERS).all_text_contents())
    assert counts == [2, 4]
    assert page.locator(_SINGLE_MARKERS).count() == 1
    assert page.errors == []


def test_bubbles_are_announced_in_the_user_language(photo_map_page):
    """A bubble is a keyboard-reachable button whose accessible name comes from i18n, not the plugin's English."""
    page = photo_map_page
    bubble = page.locator(f'{_CLUSTERS}[aria-label="4 photos"]')

    assert bubble.count() == 1
    assert bubble.get_attribute('role') == 'button'
    assert bubble.get_attribute('tabindex') == '0'

    page.evaluate("async () => { await i18n.setLanguage('de'); await loadAstrodexPhotoMap(); }")
    page.wait_for_selector(f'{_CLUSTERS}[aria-label="4 Fotos"]', timeout=30000)
    assert page.errors == []


def test_clicking_a_bubble_opens_the_slideshow_of_all_its_photos(photo_map_page):
    """A bubble click opens its photos directly (no zoom, no spiderfy), titled with their count and place."""
    page = photo_map_page

    page.locator(f'{_CLUSTERS}[aria-label="4 photos"]').click()
    page.wait_for_selector('.modal.show', timeout=10000)

    assert page.locator('.modal.show .modal-title').first.text_content() == '4 photos near Paris'
    assert page.errors == []


def test_clicking_a_single_pin_opens_that_photo(photo_map_page):
    """A pin outside any bubble opens a slideshow of its one photo, titled with its object."""
    page = photo_map_page

    page.locator(_SINGLE_MARKERS).first.click()
    page.wait_for_selector('.modal.show', timeout=10000)

    assert page.locator('.modal.show .modal-title').first.text_content() == 'M57'
    assert page.errors == []
