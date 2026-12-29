"""Browser end-to-end tests for the Equipment tab.

The lists mix a member's own equipment with what the others share: how a card copes with an
incomplete record is decided in the browser and has no Python counterpart.
"""

import json

import pytest

pytestmark = pytest.mark.e2e


def _shared(**fields):
    """A record as the list routes return it for another member's shared equipment."""
    return {'is_shared': True, 'owner_username': 'bob', **fields}


@pytest.mark.parametrize('field', ['filter_ids', 'accessory_ids'])
def test_an_incomplete_shared_combination_leaves_the_other_cards(page, live_server_url, login, field):
    """Cards after the odd one, and the tabs drawn after this one, are still shown."""
    shared = {
        'filters': [_shared(id='f1', name='Ha filter')],
        'accessories': [_shared(id='a1', name='Focuser')],
        'combinations': [
            _shared(id='odd', name='Odd combo', **{field: {'length': 1}}),
            _shared(id='fine', name='Fine combo', filter_ids=['f1'], accessory_ids=['a1']),
        ],
    }

    def answer(route):
        kind = route.request.url.split('/api/equipment/')[1].split('?')[0]
        body = json.dumps({'data': [], 'shared_from_others': shared[kind]})
        route.fulfill(status=200, content_type='application/json', body=body)

    for kind in shared:
        page.route(f'**/api/equipment/{kind}*', answer)
    login(page, live_server_url)
    page.evaluate("switchMainTab('equipment')")

    cards = page.locator('#equipment-combinations-display')
    cards.get_by_text('Fine combo').first.wait_for()
    assert cards.get_by_text('Odd combo').count() > 0
    assert page.locator('#equipment-filters-display').get_by_text('Ha filter').count() > 0


def test_an_item_other_members_use_says_so_when_deleted(page, live_server_url, login):
    """The owner reads which of their combinations use it, and how many of other members do."""
    answer = {'error': 'in_use_by_combination', 'combinations': ['My rig'], 'other_members': 2}
    page.route(
        '**/api/equipment/telescopes/t1',
        lambda route: route.fulfill(status=409, content_type='application/json', body=json.dumps(answer)),
    )
    login(page, live_server_url)
    page.on('dialog', lambda dialog: dialog.accept())

    page.evaluate("deleteEquipment('telescopes', 't1')")

    message = page.get_by_text('My rig')
    message.wait_for()
    assert '(2)' in message.inner_text()
