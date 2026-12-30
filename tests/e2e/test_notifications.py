"""End-to-end tests of the Web Push subscription kept by the browser (static/js/notifications.js)."""

import pytest

pytestmark = pytest.mark.e2e

_KEYS = {'p256dh': 'BNc-_x', 'auth': 'k9='}
_FCM = 'https://fcm.googleapis.com/fcm/send'
_MEMBER = ('push-member', 'push-member-password')

# A browser where notifications are allowed, with a push service that always answers: a headless
# browser has none. Its subscription outlives the page and the session, as a real one does.
_PUSH_BROWSER = """(() => {
    const KEY = 'test_browser_subscription';
    const subscription = (endpoint) => ({
        endpoint,
        options: {},
        toJSON: () => ({ endpoint, keys: { p256dh: 'BNc-_x', auth: 'k9=' } }),
        unsubscribe: async () => { localStorage.removeItem(KEY); return true; },
    });
    const pushManager = {
        getSubscription: async () => {
            const endpoint = localStorage.getItem(KEY);
            return endpoint ? subscription(endpoint) : null;
        },
        subscribe: async () => {
            const endpoint = 'https://fcm.googleapis.com/fcm/send/' + crypto.randomUUID();
            localStorage.setItem(KEY, endpoint);
            return subscription(endpoint);
        },
    };
    Object.defineProperty(ServiceWorkerRegistration.prototype, 'pushManager', { get: () => pushManager });
    Object.defineProperty(Notification, 'permission', { get: () => 'granted' });
})()"""


@pytest.mark.parametrize(
    ('endpoint', 'status', 'kept'),
    [
        ('https://updates.push.services.mozilla.com/wpush/v2/e2e', 200, True),
        ('https://push.example.com/e2e', 400, False),
    ],
)
def test_subscription_the_server_refuses_is_dropped_by_the_browser(logged_in_page, endpoint, status, kept):
    """A browser left with a subscription nothing is sent to would also silence the in-app alerts."""
    page = logged_in_page
    with page.expect_response('**/api/push/subscribe') as response:
        dropped = page.evaluate(
            """async (sent) => {
                let dropped = false;
                await _storePushSubscription({
                    toJSON: () => sent,
                    unsubscribe: async () => { dropped = true; return true; },
                });
                return dropped;
            }""",
            {'endpoint': endpoint, 'keys': _KEYS},
        )
    assert response.value.status == status
    assert dropped is not kept
    page.evaluate("() => fetch('/api/push/subscriptions', { method: 'DELETE' })")


@pytest.fixture
def push_page(page, live_server_url, login):
    """The administrator signed in, in a browser that can receive notifications."""
    page.add_init_script(_PUSH_BROWSER)
    login(page, live_server_url)
    page.evaluate('() => navigator.serviceWorker.ready.then(() => null)')
    yield page
    page.context.clear_cookies()
    login(page, live_server_url)
    page.evaluate("() => fetch('/api/push/subscriptions', { method: 'DELETE' })")


@pytest.fixture
def member(push_page, live_server_url):
    """The credentials of a second account."""
    username, password = _MEMBER
    users_url = f'{live_server_url}/api/users'
    # A context of its own: the test signs the page in and out
    admin = push_page.context.browser.new_context()
    try:
        admin.request.post(f'{live_server_url}/api/auth/login', data={'username': 'admin', 'password': 'admin'})
        created = admin.request.post(users_url, data={'username': username, 'password': password, 'role': 'user'})
        assert created.ok, created.text()
        yield _MEMBER
        (user_id,) = [user['user_id'] for user in admin.request.get(users_url).json() if user['username'] == username]
        assert admin.request.delete(f'{users_url}/{user_id}').ok
    finally:
        admin.close()


def _browser_endpoint(page):
    return page.evaluate("() => localStorage.getItem('test_browser_subscription')")


def _registered_tails(page):
    """The devices the server sends the notifications of the signed-in account to."""
    listed = page.evaluate("() => fetch('/api/push/subscriptions').then(r => r.json())")
    return [entry['endpoint_tail'] for entry in listed['subscriptions']]


def _turn_on(page):
    page.evaluate('() => _turnPushOn()')
    endpoint = _browser_endpoint(page)
    assert endpoint and _registered_tails(page) == [endpoint[-20:]]
    return endpoint


def _settle(page):
    """The registration a page load starts on its own, run again to its end."""
    page.evaluate('() => registerPushIfGranted()')


def test_signing_out_stops_the_notifications_and_signing_in_again_brings_them_back(push_page, live_server_url, login):
    """The browser remembers who asked for them."""
    page = push_page
    _turn_on(page)

    with page.expect_navigation(url='**/login'):
        page.evaluate("() => { handleLogout(new Event('click')); }")
    assert _browser_endpoint(page) is None

    login(page, live_server_url)
    _settle(page)
    endpoint = _browser_endpoint(page)
    assert _registered_tails(page) == [endpoint[-20:]]


def test_the_next_member_gets_no_notifications_without_asking(push_page, live_server_url, login, member):
    """The first one left without signing out: nothing of theirs is shown any more either."""
    page = push_page
    _turn_on(page)
    page.context.clear_cookies()

    login(page, live_server_url, *member)
    page.wait_for_function("() => localStorage.getItem('test_browser_subscription') === null")
    assert _registered_tails(page) == []

    page.evaluate("() => { switchMainTab('my-settings'); initNotificationSettingsUI(); }")
    page.wait_for_function("() => document.getElementById('notif-enable-btn').style.display === ''")
    page.evaluate("() => document.getElementById('notif-enable-btn').click()")
    page.wait_for_function("() => localStorage.getItem('test_browser_subscription') !== null")
    page.wait_for_function("() => document.getElementById('notif-enable-btn').style.display === 'none'")
    _settle(page)
    assert _registered_tails(page) == [_browser_endpoint(page)[-20:]]

    # Back to the first one, whose list was emptied when the member took the browser over
    page.context.clear_cookies()
    login(page, live_server_url)
    _settle(page)
    assert _registered_tails(page) == [_browser_endpoint(page)[-20:]]


def test_a_browser_registered_by_an_earlier_version_stays_registered(push_page, live_server_url):
    """That version did not keep who asked for the notifications: the server knows."""
    page = push_page
    endpoint = _turn_on(page)
    page.evaluate("() => localStorage.removeItem('myastroboard_push_accounts')")

    _settle(page)

    assert _browser_endpoint(page) == endpoint
    assert _registered_tails(page) == [endpoint[-20:]]
    assert page.evaluate('() => _isPushWanted()') is True


def test_removing_this_browser_from_the_list_turns_it_off(push_page):
    """The next page load does not register it again."""
    page = push_page
    _turn_on(page)
    page.evaluate("() => { switchMainTab('my-settings'); initNotificationSettingsUI(); }")

    page.wait_for_selector('#notif-sub-list button', state='attached')
    page.evaluate("() => document.querySelector('#notif-sub-list button').click()")
    page.wait_for_function("() => localStorage.getItem('test_browser_subscription') === null")

    _settle(page)
    assert _browser_endpoint(page) is None
    assert _registered_tails(page) == []
