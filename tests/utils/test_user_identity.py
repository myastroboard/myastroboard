"""Tests for utils.user_identity - display name, profile record, avatar processing."""

import io
import types

import pytest
from PIL import Image

from tests.utils.picture_files import png_announcing
from utils import user_identity
from utils.user_identity import ProfileError


def _user(**profile):
    return types.SimpleNamespace(user_id='u-1', username='alice', profile=profile or None)


def _image_bytes(fmt='PNG', size=(300, 200), mode='RGB', exif=None):
    buffer = io.BytesIO()
    image = Image.new(mode, size, (10, 120, 200) if mode == 'RGB' else (10, 120, 200, 128))
    kwargs = {'exif': exif} if exif is not None else {}
    image.save(buffer, format=fmt, **kwargs)
    return buffer.getvalue()


class TestSanitizeProfile:
    def test_defaults_are_private(self):
        profile = user_identity.sanitize_profile(None)
        assert profile['display_name'] is None
        assert profile['community']['listed'] is False
        assert profile['community']['show_equipment'] is False

    def test_junk_values_fall_back_to_defaults(self):
        profile = user_identity.sanitize_profile(
            {
                'display_name': 'x' * 99,
                'bio': 42,
                'avatar': {'filename': '../../etc/passwd'},
                'community': {'listed': 'yes', 'show_stats': False, 'unknown': True},
            }
        )
        assert profile['display_name'] is None
        assert profile['bio'] == ''
        assert profile['avatar'] is None
        assert profile['community']['listed'] is False
        assert profile['community']['show_stats'] is False
        assert 'unknown' not in profile['community']

    def test_valid_avatar_is_kept(self):
        avatar = {'filename': 'u-1_avatar_0123456789abcdef.webp', 'updated_at': '2026-01-01'}
        assert user_identity.sanitize_profile({'avatar': avatar})['avatar'] == avatar

    def test_long_stored_bio_is_truncated(self):
        assert len(user_identity.sanitize_profile({'bio': 'y' * 500})['bio']) == user_identity.BIO_MAX_LENGTH


class TestPublicPage:
    def test_closed_and_empty_by_default(self):
        page = user_identity.default_profile()['public_page']
        assert page['enabled'] is False
        assert page['indexable'] is False
        shown = {block for block in user_identity.PUBLIC_PAGE_BLOCKS if page[f'show_{block}']}
        assert shown == {'gallery'}  # which holds nothing until a picture is marked

    @pytest.mark.parametrize(
        'stored',
        [
            'yes',
            ['enabled'],
            {'enabled': 'true', 'slug': 'my-page'},
            {'enabled': True},
            {'enabled': True, 'slug': '../../etc'},
            {'enabled': True, 'slug': ['my-page']},
        ],
    )
    def test_a_damaged_record_is_a_closed_page(self, stored):
        assert user_identity.sanitize_profile({'public_page': stored})['public_page']['enabled'] is False
        assert user_identity.public_page_path(_user(public_page=stored)) is None

    def test_a_stored_record_survives(self):
        stored = {'enabled': True, 'slug': 'my-page', 'title': 'Hello', 'show_conditions': True, 'extra': 1}
        page = user_identity.sanitize_profile({'public_page': stored})['public_page']
        assert (page['enabled'], page['slug'], page['title'], page['show_conditions']) == (
            True,
            'my-page',
            'Hello',
            True,
        )
        assert 'extra' not in page
        assert user_identity.public_page_path(_user(public_page=stored)) == '/u/my-page'

    @pytest.mark.parametrize(
        ('slug', 'usable'),
        [
            ('my-page', True),
            ('m31', True),
            ('a' * 40, True),
            ('a' * 41, False),
            ('ab', False),
            ('-abc', False),
            ('abc-', False),
            ('a--b', False),
            ('My-Page', False),
            ('my_page', False),
            ('my.page', False),
            ('my-page' + chr(10), False),
            ('caf' + chr(0xE9), False),
            ('a%2fb', False),
            (None, False),
            (123, False),
        ],
    )
    def test_addresses(self, slug, usable):
        assert user_identity.is_public_slug(slug) is usable

    @pytest.mark.parametrize(
        ('slug', 'name', 'same'),
        [
            ('jean-dupont', 'Jean.Dupont', True),
            ('jeandupont', 'jean dupont', True),
            ('helene', 'H' + chr(0xE9) + 'l' + chr(0xE8) + 'ne', True),
            ('jean-dupont-sky', 'Jean.Dupont', False),
            ('orion', chr(0x30A2) + chr(0x30A4), False),
        ],
    )
    def test_an_address_that_spells_a_name(self, slug, name, same):
        assert user_identity.reads_like(slug, name) is same

    def test_texts_are_cleaned(self):
        profile = user_identity.apply_public_page_update(
            None,
            {'title': '  My' + chr(0) + chr(10) + ' sky ', 'about': 'one' + chr(10) * 5 + 'two' + chr(0x202E)},
        )
        assert profile['public_page']['title'] == 'My sky'
        assert profile['public_page']['about'] == 'one' + chr(10) * 2 + 'two'

    def test_the_rest_of_the_profile_is_left_alone(self):
        before = {'display_name': 'Vega', 'bio': 'text', 'community': {'listed': True}}
        after = user_identity.apply_public_page_update(before, {'slug': 'my-page', 'display_name': 'Other'})
        assert after['display_name'] == 'Vega'
        assert after['community']['listed'] is True
        assert 'display_name' not in after['public_page']


class TestDisplayName:
    @pytest.mark.parametrize(
        ('raw', 'expected'),
        # NFC: a combining accent is folded into the precomposed letter
        [('  Sam   Lee ', 'Sam Lee'), ('', None), ('   ', None), (None, None), ('Aná', 'Aná')],
    )
    def test_normalization(self, raw, expected):
        assert user_identity.normalize_display_name(raw) == expected

    @pytest.mark.parametrize('raw', ['bad\x00name', 'zero​width', 'x' * 41, 7])
    def test_rejections(self, raw):
        with pytest.raises(ProfileError):
            user_identity.normalize_display_name(raw)

    def test_falls_back_to_login_name(self):
        assert user_identity.display_name_of(_user()) == 'alice'
        assert user_identity.display_name_of(_user(display_name='Alice A.')) == 'Alice A.'
        assert user_identity.display_name_of({'username': 'bob', 'profile': None}) == 'bob'

    def test_a_chosen_name_never_falls_back_to_the_login_name(self):
        assert user_identity.chosen_name_of(_user()) is None
        assert user_identity.chosen_name_of(_user(display_name='Alice A.')) == 'Alice A.'


class TestNameKey:
    """Names that read the same have one key. The characters are given by their code point."""

    @pytest.mark.parametrize(
        ('codes', 'reads_as'),
        [
            ([0x41, 0x44, 0x4D, 0x49, 0x4E], 'admin'),  # capitals
            ([0x61, 0x64, 0x34F, 0x6D, 0x69, 0x6E], 'admin'),  # combining grapheme joiner
            ([0x61, 0x64, 0x3164, 0x6D, 0x69, 0x6E], 'admin'),  # Hangul filler
            ([0x61, 0x64, 0xFFA0, 0x6D, 0x69, 0x6E], 'admin'),  # half-width Hangul filler
            ([0x61, 0x64, 0x115F, 0x1160, 0x6D, 0x69, 0x6E], 'admin'),  # Hangul jamo fillers
            ([0x61, 0x64, 0x6D, 0x69, 0x6E, 0xFE0F], 'admin'),  # variation selector
            ([0x61, 0x64, 0x6D, 0x69, 0x6E, 0xE0100], 'admin'),  # supplementary variation selector
            ([0x2800, 0x61, 0x64, 0x6D, 0x69, 0x6E], 'admin'),  # empty Braille cell
            ([0x61, 0x64, 0x200B, 0x6D, 0x69, 0x6E], 'admin'),  # zero width space
            ([0xFF21, 0xFF44, 0xFF4D, 0xFF49, 0xFF4E], 'admin'),  # full width
            ([0x430, 0x64, 0x6D, 0x456, 0x6E], 'admin'),  # Cyrillic a and i
            ([0x391, 0x64, 0x6D, 0x3B9, 0x6E], 'admin'),  # Greek capital alpha and iota
            ([0x412, 0x4F, 0x412], 'bob'),  # Cyrillic capital, drawn like a B
            ([0x53, 0x61, 0x6D, 0xA0, 0x2003, 0x4C, 0x65, 0x65], 'sam lee'),  # other spaces
        ],
    )
    def test_the_same_reading_has_the_same_key(self, codes, reads_as):
        assert user_identity.name_key(''.join(map(chr, codes))) == user_identity.name_key(reads_as)

    def test_different_names_keep_different_keys(self):
        names = ['admin', 'admin2', 'ad min', 'Adm\u00efn', 'Sam', 'Lee', chr(0x1F52D), chr(0x661F)]
        assert len({user_identity.name_key(name) for name in names}) == len(names)

    @pytest.mark.parametrize('name', [None, 7, '', ' ', chr(0x3164), chr(0x2800) + chr(0x34F)])
    def test_a_name_that_shows_nothing_has_an_empty_key(self, name):
        assert user_identity.name_key(name) == ''

    @pytest.mark.parametrize('name', [chr(0x3164), chr(0x2800) * 3, chr(0x34F) + ' ' + chr(0xFFA0)])
    def test_a_display_name_has_to_show_something(self, name):
        with pytest.raises(ProfileError):
            user_identity.apply_profile_update({}, {'display_name': name})

    def test_names_are_stored_as_typed(self):
        """The key is for comparing only: an emoji keeps its variation selector."""
        name = 'Sam ' + chr(0x2600) + chr(0xFE0F)
        assert user_identity.apply_profile_update({}, {'display_name': name})['display_name'] == name


class TestApplyProfileUpdate:
    def test_partial_update_keeps_the_rest(self):
        start = user_identity.sanitize_profile({'display_name': 'Sam', 'bio': 'Hello'})
        updated = user_identity.apply_profile_update(start, {'community': {'listed': True, 'bogus': 1}})
        assert updated['display_name'] == 'Sam'
        assert updated['bio'] == 'Hello'
        assert updated['community']['listed'] is True

    def test_bio_cleanup(self):
        updated = user_identity.apply_profile_update({}, {'bio': 'a\r\n\r\n\r\n\r\nb\x07  \n'})
        assert updated['bio'] == 'a\n\nb'
        assert user_identity.apply_profile_update({}, {'bio': None})['bio'] == ''

    @pytest.mark.parametrize(
        'updates',
        ['nope', {'bio': 3}, {'bio': 'z' * 281}, {'community': []}, {'community': {'listed': 1}}],
    )
    def test_invalid_updates(self, updates):
        with pytest.raises(ProfileError):
            user_identity.apply_profile_update({}, updates)


class TestVisibility:
    def test_blocks_need_the_member_to_be_listed(self):
        assert not user_identity.shows_block(_user(community={'show_stats': True}), 'stats')
        assert user_identity.shows_block(_user(community={'listed': True}), 'stats')
        assert not user_identity.shows_block(_user(community={'listed': True}), 'equipment')
        assert user_identity.is_listed(_user(community={'listed': True}))

    @pytest.mark.parametrize(
        ('config', 'expected'),
        [({}, True), ({'community': {'enabled': False}}, False), ({'community': 'junk'}, True), (None, True)],
    )
    def test_admin_switch(self, config, expected):
        assert user_identity.community_enabled(config) is expected

    def test_public_identity(self):
        identity = user_identity.public_identity(_user(display_name='Sam'))
        assert identity['display_name'] == 'Sam'
        assert identity['has_avatar'] is False
        assert identity['avatar_url'].startswith('/api/users/u-1/avatar?v=')

    def test_avatar_url_changes_with_the_picture(self):
        first = user_identity.avatar_url(_user(avatar={'filename': 'u-1_avatar_0123456789abcdef.webp'}))
        second = user_identity.avatar_url(_user(avatar={'filename': 'u-1_avatar_fedcba9876543210.webp'}))
        assert first.endswith('v=0123456789abcdef')
        assert first != second


class TestAvatarProcessing:
    @pytest.mark.parametrize(('fmt', 'mode'), [('PNG', 'RGB'), ('PNG', 'RGBA'), ('JPEG', 'RGB'), ('WEBP', 'RGB')])
    def test_output_is_a_square_webp_without_metadata(self, fmt, mode):
        exif = Image.Exif()
        exif[0x010F] = 'CameraMaker'
        data = _image_bytes(fmt, mode=mode, exif=exif if fmt == 'JPEG' else None)
        output = user_identity.process_avatar(data)
        with Image.open(io.BytesIO(output)) as image:
            assert image.format == 'WEBP'
            assert image.size == (user_identity.AVATAR_SIZE, user_identity.AVATAR_SIZE)
            assert not image.info.get('exif')

    def test_rejects_garbage_and_empty(self):
        with pytest.raises(ProfileError):
            user_identity.process_avatar(b'not an image')
        with pytest.raises(ProfileError):
            user_identity.process_avatar(b'')

    def test_rejects_oversized_files_and_pictures(self, monkeypatch):
        monkeypatch.setattr(user_identity, 'AVATAR_MAX_UPLOAD_BYTES', 10)
        with pytest.raises(ProfileError) as raised:
            user_identity.process_avatar(_image_bytes())
        assert raised.value.key == 'profile.error_avatar_too_large'
        monkeypatch.setattr(user_identity, 'AVATAR_MAX_UPLOAD_BYTES', 10_000_000)
        with pytest.raises(ProfileError) as raised:
            user_identity.process_avatar(png_announcing(20_000, 20_000))
        assert raised.value.key == 'profile.error_avatar_too_large'


class TestAvatarFiles:
    def test_store_and_remove(self, tmp_path, monkeypatch):
        monkeypatch.setattr(user_identity, 'AVATARS_DIR', str(tmp_path))
        filename = user_identity.store_avatar('u-1', b'data')
        assert user_identity.is_avatar_filename(filename)
        assert (tmp_path / filename).read_bytes() == b'data'
        user_identity.remove_avatar_file(filename)
        assert not (tmp_path / filename).exists()
        # Missing and foreign names are ignored
        user_identity.remove_avatar_file(filename)
        user_identity.remove_avatar_file('../secret.webp')
        user_identity.remove_avatar_file(None)

    def test_store_rejects_a_malformed_user_id(self, tmp_path, monkeypatch):
        monkeypatch.setattr(user_identity, 'AVATARS_DIR', str(tmp_path))
        with pytest.raises(ProfileError):
            user_identity.store_avatar('../x', b'data')

    def test_avatar_path_refuses_foreign_names(self):
        assert user_identity.avatar_path('../../etc/passwd') is None
        assert user_identity.avatar_path('u-1_avatar_0123456789abcdef.webp').endswith('.webp')

    def test_remove_logs_os_errors(self, tmp_path, monkeypatch):
        monkeypatch.setattr(user_identity, 'AVATARS_DIR', str(tmp_path))
        filename = user_identity.store_avatar('u-1', b'data')

        def refuse(_path):
            raise PermissionError('locked')

        monkeypatch.setattr(user_identity.os, 'remove', refuse)
        user_identity.remove_avatar_file(filename)


class TestInitials:
    @pytest.mark.parametrize(
        ('name', 'initials'), [('Sam Lee', 'SL'), ('vega', 'VE'), ('jean-luc picard', 'JL'), ('', 'AL')]
    )
    def test_letters(self, name, initials):
        svg = user_identity.initials_svg(_user(display_name=name or None)).decode('utf-8')
        assert f'>{initials}<' in svg

    def test_markup_is_escaped(self):
        svg = user_identity.initials_svg(_user(display_name='<a b')).decode('utf-8')
        assert '&lt;' in svg
        assert '<a' not in svg.replace('<svg', '').replace('<circle', '').replace('<text', '')
