"""Browser end-to-end tests for what a member sees and sets about the observing locations.

My settings -> My Locations sends only the choices made there, and the cache update banner names
the location a job runs for, from its id: both live in the browser and have no Python counterpart.
"""

import uuid

import pytest

pytestmark = pytest.mark.e2e


@pytest.fixture
def member_page(page, live_server_url, login):
    """A page signed in as a new member, who can use the install default and a second location."""
    login(page, live_server_url)
    name = f'Hill {uuid.uuid4().hex[:6]}'
    created = page.request.post(
        f"{live_server_url}/api/locations",
        data={'name': name, 'latitude': 44.1, 'longitude': 3.2, 'elevation': 900, 'timezone': 'Europe/Paris'},
    )
    assert created.ok, f"could not create the location: {created.status} {created.text()}"
    location_id = created.json()['location']['id']
    username = f'places_{uuid.uuid4().hex[:8]}'
    account = page.request.post(
        f"{live_server_url}/api/users", data={'username': username, 'password': 'places-test-pw', 'role': 'user'}
    )
    assert account.ok, f"could not create the account: {account.status} {account.text()}"

    page.request.post(f"{live_server_url}/api/auth/logout")
    login(page, live_server_url, username=username, password='places-test-pw')
    yield page, location_id, name

    page.request.post(f"{live_server_url}/api/auth/logout")
    login(page, live_server_url)
    page.request.delete(f"{live_server_url}/api/locations/{location_id}")


def test_default_location_and_order_are_saved_from_my_settings(member_page, live_server_url):
    """Choosing another default location and moving it first survives a reload, with both locations kept."""
    page, location_id, name = member_page
    page.goto(f"{live_server_url}/#my-settings/location")
    page.wait_for_selector('#my-location-order-list li')
    assert page.locator('#my-location-order-list li').count() == 2

    page.select_option('#pref-default-location', location_id)
    row = page.locator('#my-location-order-list li', has_text=name)
    if row.locator('button').first.is_enabled():
        row.locator('button').first.click()
    page.click('#save-my-location-btn')
    page.wait_for_selector('#my-location-message.alert-success')

    mine = page.request.get(f"{live_server_url}/api/locations/mine").json()
    assert mine['default_location_id'] == location_id
    assert [location['id'] for location in mine['locations']][0] == location_id
    assert len(mine['locations']) == 2


@pytest.mark.parametrize('known', [True, False])
def test_update_banner_names_the_location_from_its_id(member_page, known):
    """The banner shows the location's name for one the account can use, and never a bare id."""
    page, location_id, name = member_page
    status = {
        'cache_status': False,
        'in_progress': True,
        'progress_percent': 40,
        'current_step': 4,
        'total_steps': 10,
        'step_name': f'sun_report@{location_id}',
        'location_names': {location_id: name} if known else {},
    }
    page.route('**/api/cache', lambda route: route.fulfill(json=status))

    page.evaluate('checkCacheStatus()')

    page.wait_for_function("document.getElementById('cache-banner-detail').textContent.trim() !== ''")
    detail = page.text_content('#cache-banner-detail')
    assert location_id not in detail
    assert (f'({name})' in detail) is known
