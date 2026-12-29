"""End-to-end tests of the Web Push subscription kept by the browser (static/js/notifications.js)."""

import pytest

pytestmark = pytest.mark.e2e

_KEYS = {'p256dh': 'BNc-_x', 'auth': 'k9='}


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
