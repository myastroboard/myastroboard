"""What goes on a public page (community/public_page.py): the evening, the gallery, the figures."""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from community import public_page
from utils import user_identity

SITE = {'id': 'site-1', 'name': 'Site', 'timezone': 'Europe/Paris'}
DAWN = datetime(2026, 11, 13, 4, 37, tzinfo=UTC)


def _page(**changes):
    settings = {
        **user_identity.default_profile()['public_page'],
        'enabled': True,
        'slug': 'my-page',
        'location_id': SITE['id'],
        'show_conditions': True,
        **changes,
    }
    return public_page.PublicPage(SimpleNamespace(user_id='u1', preferences={}, profile={}), settings)


def _night(dawn, **changes):
    """A night of the stored outlook whose darkness ends at *dawn*."""
    return {
        'date': (dawn - timedelta(hours=12)).date().isoformat(),
        'start': (dawn - timedelta(hours=11)).isoformat(),
        'end': dawn.isoformat(),
        'dark_hours': 11.0,
        'moonless_hours': 9.0,
        'moon_illumination_percent': 12,
        'available': True,
        'score': 8.0,
        'verdict': 'clear',
        **changes,
    }


@pytest.fixture
def caches(monkeypatch):
    """The caches of the scheduler, as a dictionary the test fills."""
    stored = {'week_outlook': None, 'moon_report': {'moon': {'phase_name': 'New Moon'}}}
    monkeypatch.setattr(public_page.cache_store, 'load_location_cache', lambda name, _location: {'data': stored[name]})
    monkeypatch.setattr(public_page, 'get_locations_for_user', lambda _config, _user: [SITE])
    public_page.clear_caches()
    yield stored
    public_page.clear_caches()


def _week(*nights):
    return {'timezone': 'Europe/Paris', 'nights': list(nights)}


class TestEvening:
    def test_changes_at_fixed_hours_not_when_the_site_gets_light(self, caches):
        """Somebody asking every minute must not learn when the night of the site ends."""
        caches['week_outlook'] = _week(
            _night(DAWN, score=8.0), _night(DAWN + timedelta(days=1), score=2.0, verdict='overcast')
        )
        changes, previous = [], None
        moment = datetime(2026, 11, 12, 18, 0, tzinfo=UTC)
        while moment < datetime(2026, 11, 13, 18, 0, tzinfo=UTC):
            shown = public_page.conditions(_page(), {}, moment)
            if previous is not None and shown != previous:
                changes.append(moment)
            previous = shown
            moment += timedelta(minutes=7)
        assert len(changes) == 1
        assert changes[0].hour == 6  # the next slot after dawn, not dawn itself

    def test_a_new_forecast_waits_for_the_next_slot_too(self, caches):
        """A change in between would give the time at which the night was dropped."""
        caches['week_outlook'] = _week(_night(DAWN, score=8.0))
        early = datetime(2026, 11, 13, 1, 0, tzinfo=UTC)
        assert public_page.conditions(_page(), {}, early)['score'] == 8
        caches['week_outlook'] = _week(_night(DAWN, score=3.0))
        assert public_page.conditions(_page(), {}, early + timedelta(hours=4))['score'] == 8

    @pytest.mark.parametrize(
        'score, shown, level',
        [(8.4, 8, 'good'), (5.6, 6, 'good'), (5.4, 5, 'fair'), (3.4, 3, 'poor'), (0.2, 0, 'poor')],
    )
    def test_the_score_is_rounded(self, caches, score, shown, level):
        caches['week_outlook'] = _week(_night(DAWN, score=score))
        evening = public_page.conditions(_page(), {}, DAWN - timedelta(hours=8))
        assert (evening['score'], evening['level']) == (shown, level)

    def test_a_night_that_never_gets_dark_reads_like_one_without_forecast(self, caches):
        """It only happens far enough north or south."""
        bright = _night(DAWN, available=False, verdict='no_darkness', start=None, end=None)
        bright.pop('score')
        unknown = {**_night(DAWN, available=False, verdict='no_data')}
        unknown.pop('score')
        moment, seen = DAWN - timedelta(hours=8), []
        for night in (bright, unknown):
            public_page.clear_caches()
            caches['week_outlook'] = _week(night)
            seen.append(public_page.conditions(_page(), {}, moment))
        assert seen[0] == seen[1]
        assert seen[0]['score'] is None and seen[0]['verdict'] is None

    def test_only_these_fields(self, caches):
        caches['week_outlook'] = _week(_night(DAWN))
        evening = public_page.conditions(_page(), {}, DAWN - timedelta(hours=8))
        assert set(evening) == {'score', 'level', 'verdict', 'moon_phase', 'moon_illumination'}

    def test_nothing_without_a_forecast_and_it_is_tried_again(self, caches):
        moment = DAWN - timedelta(hours=8)
        assert public_page.conditions(_page(), {}, moment) is None
        caches['week_outlook'] = _week(_night(DAWN))
        assert public_page.conditions(_page(), {}, moment) is not None

    @pytest.mark.parametrize('changes', [{'show_conditions': False}, {'location_id': ''}, {'location_id': 'gone'}])
    def test_not_shown(self, caches, changes):
        caches['week_outlook'] = _week(_night(DAWN))
        assert public_page.conditions(_page(**changes), {}, DAWN - timedelta(hours=8)) is None


class TestGallery:
    @pytest.fixture
    def stored(self, monkeypatch):
        """The Astrodex of the member, read once for each revision."""
        store = {'revision': 1, 'items': [], 'reads': 0}

        def _load(_user_id):
            store['reads'] += 1
            return {'items': store['items']}

        monkeypatch.setattr(public_page.astrodex, 'load_user_astrodex', _load)
        monkeypatch.setattr(
            public_page.astrodex, 'picture_file_path', lambda _user, name: f'/images/{name}' if name else None
        )
        monkeypatch.setattr(public_page.documents, 'kind_revision', lambda _kind: store['revision'])
        public_page.clear_caches()
        yield store
        public_page.clear_caches()

    def _item(self, name, *pictures):
        return {'name': name, 'pictures': list(pictures)}

    def test_newest_first_and_bounded(self, stored):
        stored['items'] = [
            self._item(
                'M 31',
                *(
                    {
                        'filename': f'{day}.jpg',
                        'public_id': f'{day:016x}',
                        'date': f'2026-{1 + day // 28:02d}-{1 + day % 28:02d}',
                    }
                    for day in range(70)
                ),
            )
        ]
        shown = public_page.gallery(_page(), {})
        assert len(shown) == public_page.GALLERY_LIMIT
        assert [picture.day for picture in shown] == sorted((picture.day for picture in shown), reverse=True)
        assert shown[0].path == '/images/69.jpg'

    def test_read_again_only_when_an_astrodex_changed(self, stored):
        for _ in range(3):
            assert public_page.gallery(_page(), {}) == ()
        assert stored['reads'] == 1
        stored['items'] = [self._item('M 31', {'filename': 'a.jpg', 'public_id': 'a' * 16})]
        stored['revision'] = 2
        assert len(public_page.gallery(_page(), {})) == 1

    def test_odd_values_do_not_stop_the_page(self, stored):
        stored['items'] = [
            self._item(
                'M 31',
                {'filename': 'a.jpg', 'public_id': 'a' * 16, 'date': 'last summer', 'integration_minutes': 'long'},
                {'filename': '', 'public_id': 'b' * 16},
                {'filename': 'c.jpg'},
            )
        ]
        (picture,) = public_page.gallery(_page(), {})
        assert (picture.day, picture.minutes) == ('', None)


class TestBadges:
    def test_the_highest_of_each_family_without_its_day(self):
        badge = {
            'group': 'g',
            'rule': 'integration_hours',
            'icon': 'bi-clock',
            'catalogue': None,
            'object_class': None,
            'complete_catalogue': False,
            'earned_on': '2026-11-12',
        }
        badges = [
            {**badge, 'id': 'hours_100', 'family': 'hours', 'tier': 2, 'target': 100},
            {**badge, 'id': 'hours_10', 'family': 'hours', 'tier': 1, 'target': 10},
            {**badge, 'id': 'objects_10', 'family': 'objects', 'tier': 1, 'target': 10},
        ]
        shown = public_page._highest_badges(badges)
        assert [entry['id'] for entry in shown] == ['hours_100', 'objects_10']
        assert all('earned_on' not in entry for entry in shown)

    def test_hidden_when_the_member_turned_badges_off(self, monkeypatch):
        page = _page(show_badges=True, show_conditions=False, show_gallery=False)
        page.user.preferences = {'achievements_enabled': False}
        monkeypatch.setattr(public_page, '_member_figures', lambda *_args: pytest.fail('not needed'))
        assert public_page.build_blocks(page, {}, {}) == {}
