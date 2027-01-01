"""The pictures of a public page (community/public_gallery.py): which ones, their names, filters and order."""

import pytest

from community import public_gallery

USER = 'user-1'


@pytest.fixture
def stored(monkeypatch):
    """The Astrodex of the member, read once for each revision."""
    store = {'revision': 1, 'items': [], 'reads': 0, 'key': 'instance-secret'}

    def _load(_user_id):
        store['reads'] += 1
        return {'items': store['items']}

    monkeypatch.setattr(public_gallery.astrodex, 'load_user_astrodex', _load)
    monkeypatch.setattr(
        public_gallery.astrodex, 'picture_file_path', lambda _user, name: f'/images/{name}' if name else None
    )
    monkeypatch.setattr(public_gallery.documents, 'kind_revision', lambda _kind: store['revision'])
    monkeypatch.setattr(public_gallery, 'load_or_generate_secret_key', lambda: store['key'])
    public_gallery.clear_cache()
    yield store
    public_gallery.clear_cache()


def _item(name, *pictures, **fields):
    for number, picture in enumerate(pictures):
        picture.setdefault('id', f'{name}-{number}')
        picture.setdefault('filename', f'{name}-{number}.jpg')
    return {'name': name, 'pictures': list(pictures), **fields}


def _taken(month, minutes, **fields):
    return {'date': f'2026-{month}-01', 'integration_minutes': minutes, **fields}


def _names(view):
    return [picture.object_name for picture in view.pictures]


class TestPictures:
    def test_all_of_them_but_the_excluded_ones(self, stored):
        stored['items'] = [_item('M 31', {}, {'public_excluded': True}), _item('M 33', {})]
        shown = public_gallery.pictures_of(USER)
        assert sorted(picture.path for picture in shown) == ['/images/M 31-0.jpg', '/images/M 33-0.jpg']

    def test_newest_first_and_bounded(self, stored, monkeypatch):
        monkeypatch.setattr(public_gallery, 'GALLERY_LIMIT', 60)
        stored['items'] = [
            _item('M 31', *({'date': f'2026-{1 + day // 28:02d}-{1 + day % 28:02d}'} for day in range(70)))
        ]
        shown = public_gallery.pictures_of(USER)
        assert len(shown) == 60
        assert [picture.day for picture in shown] == sorted((picture.day for picture in shown), reverse=True)
        assert shown[0].path == '/images/M 31-69.jpg'

    def test_read_again_only_when_an_astrodex_changed(self, stored):
        for _ in range(3):
            assert public_gallery.pictures_of(USER) == ()
        assert stored['reads'] == 1
        stored['items'] = [_item('M 31', {})]
        stored['revision'] = 2
        assert len(public_gallery.pictures_of(USER)) == 1

    def test_odd_values_do_not_stop_the_page(self, stored):
        stored['items'] = [
            _item('M 31', {'date': 'last summer', 'integration_minutes': 'long', 'rating': 'five'}, {'filename': ''}),
        ]
        (picture,) = public_gallery.pictures_of(USER)
        assert (picture.day, picture.minutes, picture.rating) == ('', None, None)

    def test_a_type_or_a_constellation_typed_by_hand_is_not_shown(self, stored):
        """Both are free text in an Astrodex: only what the application knows is named."""
        stored['items'] = [
            _item('M 42', {}, type='Emission Nebula', constellation='Ori'),
            _item('Mine', {}, type='my secret garden', constellation='behind the shed'),
        ]
        by_name = {picture.object_name: picture for picture in public_gallery.pictures_of(USER)}
        known, unknown = by_name['M 42'], by_name['Mine']
        assert (known.kind, known.type_key, known.constellation) == (
            'nebula',
            'skytonight.type_emission_nebula',
            'orion',
        )
        assert (unknown.kind, unknown.type_key, unknown.constellation) == ('other', '', '')


class TestNames:
    def test_a_name_says_nothing_about_the_record(self, stored):
        stored['items'] = [_item('M 31', {}, {})]
        names = [picture.public_id for picture in public_gallery.pictures_of(USER)]
        assert len(set(names)) == 2
        assert all(public_gallery.is_public_name(name) for name in names)

    def test_the_same_name_again_as_long_as_the_picture_stays(self, stored):
        """Written nowhere, it has to come out the same in every process and after a restart."""
        stored['items'] = [_item('M 31', {})]
        before = public_gallery.pictures_of(USER)[0].public_id
        public_gallery.clear_cache()
        assert public_gallery.pictures_of(USER)[0].public_id == before

    def test_it_cannot_be_worked_out_without_the_secret_of_the_instance(self, stored):
        stored['items'] = [_item('M 31', {})]
        before = public_gallery.pictures_of(USER)[0].public_id
        public_gallery.clear_cache()
        stored['key'] = 'another instance'
        assert public_gallery.pictures_of(USER)[0].public_id != before

    def test_found_by_that_name_only(self, stored):
        stored['items'] = [_item('M 31', {'id': 'abc', 'filename': 'abc.jpg'})]
        (picture,) = public_gallery.pictures_of(USER)
        assert public_gallery.find_picture(USER, picture.public_id) == picture
        for other in ('abc', 'abc.jpg', '0' * 16, '', picture.public_id.upper()):
            assert public_gallery.find_picture(USER, other) is None


class TestView:
    @pytest.fixture
    def pictures(self, stored):
        """In the order of their days: M 2, M 10, M 42, NGC 7000, and one without anything."""
        nebula, cluster = {'type': 'Nebula'}, {'type': 'Globular Cluster'}
        stored['items'] = [
            _item('M 42', _taken('02', 60, rating=5), **nebula, constellation='Ori'),
            _item('M 10', _taken('03', None, rating=3), **cluster, constellation='Ophiuchus'),
            _item('M 2', _taken('04', 90), **cluster, constellation='Aqr'),
            _item('NGC 7000', _taken('01', 300), **nebula, constellation='Cygnus'),
            _item('Zeta', {}),
        ]
        return public_gallery.pictures_of(USER)

    @pytest.mark.parametrize(
        'sort, names',
        [
            ('newest', ['M 2', 'M 10', 'M 42', 'NGC 7000', 'Zeta']),
            ('oldest', ['NGC 7000', 'M 42', 'M 10', 'M 2', 'Zeta']),
            ('longest', ['NGC 7000', 'M 2', 'M 42', 'M 10', 'Zeta']),
            ('best', ['M 42', 'M 10', 'M 2', 'NGC 7000', 'Zeta']),
            ('name', ['M 2', 'M 10', 'M 42', 'NGC 7000', 'Zeta']),
            ('rating; DROP TABLE', ['M 2', 'M 10', 'M 42', 'NGC 7000', 'Zeta']),
        ],
    )
    def test_orders(self, pictures, sort, names):
        """What has nothing to compare comes last."""
        assert _names(public_gallery.view(pictures, sort=sort)) == names

    def test_only_the_orders_that_sort_something(self, stored):
        stored['items'] = [_item('M 31', {}), _item('M 33', {})]
        assert public_gallery.view(public_gallery.pictures_of(USER)).sorts == ('newest', 'oldest', 'name')

    def test_filters(self, pictures):
        view = public_gallery.view(pictures, kind='nebula')
        assert _names(view) == ['M 42', 'NGC 7000']
        assert (view.found, view.total) == (2, 5)
        assert _names(public_gallery.view(pictures, kind='nebula', constellation='orion')) == ['M 42']

    def test_a_filter_offers_what_the_other_one_leaves(self, pictures):
        """No choice leads to an empty page."""
        view = public_gallery.view(pictures, kind='cluster')
        assert view.kinds == {'nebula': 2, 'cluster': 2, 'other': 1}
        assert view.constellations == {'aquarius': 1, 'ophiuchus': 1}
        assert public_gallery.view(pictures, constellation='orion').kinds == {'nebula': 1}

    def test_two_filters_without_anything_in_common(self, pictures):
        """An old link, once the pictures it was made for are gone."""
        view = public_gallery.view(pictures, kind='cluster', constellation='orion')
        assert (view.pictures, view.found, view.page, view.pages) == ((), 0, 1, 1)

    def test_an_unknown_filter_is_dropped(self, pictures):
        view = public_gallery.view(pictures, kind='<b>', constellation='atlantis')
        assert (view.kind, view.constellation, view.found) == ('', '', 5)

    def test_pages(self, pictures, monkeypatch):
        monkeypatch.setattr(public_gallery, 'PAGE_SIZE', 2)
        pages = [public_gallery.view(pictures, page=number) for number in (1, 2, 3)]
        assert [_names(page) for page in pages] == [['M 2', 'M 10'], ['M 42', 'NGC 7000'], ['Zeta']]
        assert {page.pages for page in pages} == {3}

    @pytest.mark.parametrize('asked, given', [(0, 1), (-5, 1), (4, 3), (10**30, 3)])
    def test_a_page_that_does_not_exist_is_the_nearest_one(self, pictures, monkeypatch, asked, given):
        monkeypatch.setattr(public_gallery, 'PAGE_SIZE', 2)
        assert public_gallery.view(pictures, page=asked).page == given

    def test_an_empty_gallery(self):
        view = public_gallery.view(())
        assert (view.pictures, view.total, view.page, view.pages) == ((), 0, 1, 1)
