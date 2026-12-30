"""Browser end-to-end tests: what the page says once a backup is restored."""

import json

import pytest

pytestmark = pytest.mark.e2e

QUIET = {
    'status': 'success',
    'message': '3 file(s) restored successfully',
    'accounts': [],
    'screens_left_out': 0,
    'pictures_not_cleaned': 0,
    'proxy_trust_left_out': False,
}


def _restore(page, answer):
    """Send a file through the form; the server's answer is the one given here."""
    page.route(
        '**/api/backup/restore',
        lambda route: route.fulfill(status=200, content_type='application/json', body=json.dumps(answer)),
    )
    page.on('dialog', lambda dialog: dialog.accept())
    page.evaluate("switchMainTab('parameters'); switchSubTab('parameters', 'backup-restore')")
    page.set_input_files('#restore-file-input', {'name': 'backup.zip', 'mimeType': 'application/zip', 'buffer': b'PK'})
    page.click('#backup-restore-btn')
    page.wait_for_selector('#backup-restore-message', state='visible')


def test_the_page_stays_while_there_is_something_to_check(logged_in_page):
    """One line per notice, names shown as text, and the page reloads at the administrator's word."""
    page = logged_in_page
    name = 'bob <b>x</b>'
    _restore(
        page,
        {
            **QUIET,
            'accounts': [{'username': name, 'changes': ['returned', 'role', 'password', 'two_factor', 'networks']}],
            'screens_left_out': 2,
            'pictures_not_cleaned': 1,
            'proxy_trust_left_out': True,
        },
    )
    lines = page.locator('#backup-restore-message li')
    assert lines.count() == 4
    assert lines.first.inner_text().startswith(name)
    text = page.inner_text('#backup-restore-message')
    assert 'settings.' not in text and '{' not in text
    assert page.locator('#backup-restore-message b').count() == 0

    page.wait_for_timeout(2500)  # longer than the wait before the automatic reload
    assert lines.count() == 4
    with page.expect_navigation():
        page.click('#backup-restore-message button')


def test_the_page_reloads_by_itself_otherwise(logged_in_page):
    with logged_in_page.expect_navigation(timeout=10_000):
        _restore(logged_in_page, QUIET)
        assert logged_in_page.locator('#backup-restore-message li').count() == 0
